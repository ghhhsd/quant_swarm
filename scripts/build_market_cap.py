"""
历史市值构造（v5.14）：用新浪财报股本 × 腾讯不复权收盘价，
补齐 ftshare_valuation 表在 2014~2019 的 market_cap 缺口。

背景（2026-11-29 实测校验结论）：
1. FTShare 市值（东财口径 total_market_cap，单位元）最早只到 2020-01；
   价量/估值/财报已能补到 2014-12，唯独 market_cap 缺 2014~2019。
2. 新浪财报资产负债表提供「实收资本(或股本)」，实测可拉到 1998 年
   （600519 共 104 期）；腾讯不复权 close 可拉到 2010 年。
3. 数值校验：股本 × 不复权 close 与 FTShare market_cap 在 31/50 组
   误差 <0.01%；偏差源于「每股面值非 1 元」与「A+H 股口径差异」，
   表现为一个静态系数（601899=10，688981=35.33），用重叠期标定后
   全部 10 只股票误差归零。

设计要点：
- 系数用 2020~2026 重叠期（FTShare 市值 ÷ 新浪股本 ÷ 不复权价）标定一次，
  存 raw/market_cap_coefficients.json，之后复用，不必每天重标。
- 股本按 PIT 取「报告期 ≤ 目标日」的最近一期，不用未来数据。
- 构造结果 append 到 ftshare_valuation 的早期分区（只写不存在的日期），
  与 FTShare 原生分区天然拼接；不新建 source_id（对齐器只合并
  aligned 中不存在的列，新表的 market_cap 会被忽略）。
- 稀疏字段（pe/pb/ps）在早期分区留 NaN，不编造、不 ffill。

用法：
    python scripts/build_market_cap.py --calibrate     # 重新标定系数（一次性）
    python scripts/build_market_cap.py                 # 构造并写入（可重复，幂等）
    python scripts/build_market_cap.py --dry-run       # 只算不落盘
    python scripts/build_market_cap.py --verify        # 用重叠期做数值校验
"""
import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import polars as pl

from quant_swarm.core.data import DataLayout, IngestPipeline
from quant_swarm.core.data.tencent_source import TencentDataSource
from quant_swarm.core.event_log import SqliteEventLog

SINA_FINANCE_REPORT_URL = (
    "https://quotes.sina.cn/cn/api/openapi.php/"
    "CompanyFinanceService.getFinanceReport2022"
)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
      "AppleWebKit/537.36 Chrome/120.0 Safari/537.36")

TARGET_SOURCE_ID = "ftshare_valuation"
COEF_FILENAME = "market_cap_coefficients.json"
DEFAULT_CODES = [
    "300308", "300502", "688825", "688256", "300750", "300394",
    "688981", "002384", "300476", "601138", "002463", "603986",
    "300059", "601899", "688012", "600183", "688347", "000725",
    "688041", "688008", "688498", "002475", "002242", "002371",
    "600036", "300604", "603259", "600487", "600519", "600410",
]

# 标定用的重叠期采样日（FTShare 市值已覆盖 2020-01 起）
CALIBRATION_DATES = ["2024-01-02", "2025-06-16", "2026-11-27"]


def _sina_prefix(code: str) -> str:
    if code.startswith(("92", "8")):
        return "bj"
    return "sh" if code.startswith(("6", "9")) else "sz"


def asset_id(code: str) -> str:
    return code + (".SH" if code.startswith(("6", "9")) else
                   ".BJ" if code.startswith(("92", "8")) else ".SZ")


def fetch_sina_shares(code: str,
                      urlopen: Optional[Callable] = None) -> List[Tuple[str, float]]:
    """新浪资产负债表「实收资本(或股本)」序列 → [(报告期 YYYYMMDD, 股数/面值额)]。

    返回按报告期升序；数值是财报原始口径（面值 1 元时等于股数，
    面值非 1 元时需系数修正，见 calibrate_coefficient）。
    """
    opener = urlopen or urllib.request.urlopen
    params = {
        "paperCode": _sina_prefix(code) + code,
        "source": "fzb", "type": "0", "page": "1", "num": "120",
    }
    req = urllib.request.Request(
        SINA_FINANCE_REPORT_URL + "?" + urllib.parse.urlencode(params),
        headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/"},
    )
    with opener(req, timeout=25) as resp:
        raw = resp.read().decode("utf-8", "ignore")
    data = json.loads(raw)
    report_list = ((data.get("result") or {}).get("data") or {}).get("report_list") or {}
    out: List[Tuple[str, float]] = []
    for period in sorted(report_list.keys()):
        for item in (report_list[period].get("data") or []):
            title = item.get("item_title", "")
            if "股本" in title or "实收资本" in title:
                value = item.get("item_value")
                if value not in (None, "", "None"):
                    out.append((period, float(value)))
                break
    return out


def pit_shares(shares: List[Tuple[str, float]], date_str: str) -> Optional[Tuple[str, float]]:
    """PIT 取「报告期 ≤ 目标日」的最近一期股本；无可用期返回 None。"""
    target = int(date_str.replace("-", ""))
    candidates = [(k, v) for k, v in shares if int(k) <= target]
    return candidates[-1] if candidates else None


def calibrate_coefficient(ft_market_cap: float, shares: float,
                          close: float) -> Optional[float]:
    """从重叠期反推面值/口径系数 = FTShare市值 ÷ (股本 × 不复权价)。

    负向对照：任一输入非法（≤0、非有限数）返回 None，不产出系数。
    """
    import math
    if not all(math.isfinite(x) and x > 0 for x in (ft_market_cap, shares, close)):
        return None
    return ft_market_cap / (shares * close)


def build_market_cap_for_asset(code: str, shares_hist: List[Tuple[str, float]],
                               close_fetcher: Callable[[str, str, str], Dict[str, float]],
                               coef: float,
                               dates: List[str]) -> pl.DataFrame:
    """单只股票：PIT 股本 × 不复权价 × 系数 → 契约估值长表。

    close_fetcher(code, start, end) -> {date_str: close}（一次拉全区间，
    避免逐日请求）。取不到某日价格时跳过该日。
    """
    if not dates:
        return pl.DataFrame(schema={
            "date": pl.Date, "asset": pl.Utf8, "market_cap": pl.Float64,
            "pe_ratio": pl.Float64, "pb_ratio": pl.Float64, "ps_ratio": pl.Float64,
        })
    closes = close_fetcher(code, dates[0], dates[-1]) or {}
    rows = []
    for dt in dates:
        pit = pit_shares(shares_hist, dt)
        if pit is None:
            continue
        close = closes.get(dt)
        if close is None or close <= 0:
            continue
        rows.append({
            "date": date.fromisoformat(dt),
            "asset": asset_id(code),
            "market_cap": float(pit[1]) * float(close) * coef,
            "pe_ratio": None,
            "pb_ratio": None,
            "ps_ratio": None,
        })
    schema = {
        "date": pl.Date, "asset": pl.Utf8, "market_cap": pl.Float64,
        "pe_ratio": pl.Float64, "pb_ratio": pl.Float64, "ps_ratio": pl.Float64,
    }
    if not rows:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(rows, schema=schema)


def _load_coefficients(layout: DataLayout) -> Dict[str, float]:
    p = layout.raw_dir / COEF_FILENAME
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def _save_coefficients(layout: DataLayout, coefs: Dict[str, float]) -> None:
    p = layout.raw_dir / COEF_FILENAME
    p.write_text(json.dumps(coefs, ensure_ascii=False, indent=2), encoding="utf-8")


def _tencent_close_fetcher(src: TencentDataSource) -> Callable[[str, str, str], Dict[str, float]]:
    """返回一次拉全区间的 fetcher：{date_str: close}。"""
    def fetch(code: str, start: str, end: str) -> Dict[str, float]:
        df = src.load_history([code], start=start, end=end, adjust="")
        if df.height == 0:
            return {}
        return {
            str(d): float(c) for d, c in
            zip(df["date"].to_list(), df["close"].to_list())
        }
    return fetch


def _load_ftshare_market_caps(layout: DataLayout,
                             event_log: SqliteEventLog) -> pl.DataFrame:
    pipeline = IngestPipeline(layout, event_log=event_log)
    try:
        return pipeline.load_parquet(TARGET_SOURCE_ID)
    except Exception:
        return pl.DataFrame(schema={
            "date": pl.Date, "asset": pl.Utf8, "market_cap": pl.Float64,
        })


def calibrate(layout: DataLayout, codes: List[str],
              event_log: SqliteEventLog) -> Dict[str, float]:
    """用 FTShare 重叠期标定每只股票的面值/口径系数。"""
    src = TencentDataSource(event_log=event_log, request_interval=0.3, max_retries=2)
    close_fetcher = _tencent_close_fetcher(src)
    ft = _load_ftshare_market_caps(layout, event_log)
    coefs: Dict[str, float] = {}
    for i, code in enumerate(codes):
        try:
            shares_hist = fetch_sina_shares(code)
        except Exception as exc:
            print(f"[calibrate {i+1}/{len(codes)}] {code}: 股本获取失败 {str(exc)[:70]}")
            continue
        if not shares_hist:
            continue
        ratios = []
        closes = close_fetcher(code, CALIBRATION_DATES[0], CALIBRATION_DATES[-1])
        for dt in CALIBRATION_DATES:
            pit = pit_shares(shares_hist, dt)
            if pit is None:
                continue
            row = ft.filter((pl.col("asset") == asset_id(code)) &
                            (pl.col("date") == date.fromisoformat(dt)))
            if row.height == 0:
                continue
            close = closes.get(dt)
            if close is None:
                continue
            coef = calibrate_coefficient(float(row["market_cap"][0]), pit[1], close)
            if coef is not None and 0 < coef < 1000:
                ratios.append(coef)
        if ratios:
            # 多采样日取中位数，抗单点异常
            ratios.sort()
            coefs[code] = ratios[len(ratios) // 2]
            print(f"[calibrate {i+1}/{len(codes)}] {code}: coef={coefs[code]:.6f} "
                  f"(n={len(ratios)})")
        time.sleep(0.2)
    _save_coefficients(layout, coefs)
    print(f"标定完成：{len(coefs)}/{len(codes)} 只，已存 {layout.raw_dir / COEF_FILENAME}")
    return coefs


def verify(layout: DataLayout, codes: List[str], coefs: Dict[str, float],
           event_log: SqliteEventLog) -> None:
    """重叠期数值校验：构造市值 vs FTShare，输出误差分布。"""
    src = TencentDataSource(event_log=event_log, request_interval=0.2, max_retries=2)
    close_fetcher = _tencent_close_fetcher(src)
    ft = _load_ftshare_market_caps(layout, event_log)
    errs = []
    for code in codes:
        coef = coefs.get(code)
        if coef is None:
            continue
        try:
            shares_hist = fetch_sina_shares(code)
        except Exception:
            continue
        closes = close_fetcher(code, CALIBRATION_DATES[0], CALIBRATION_DATES[-1])
        for dt in CALIBRATION_DATES:
            row = ft.filter((pl.col("asset") == asset_id(code)) &
                            (pl.col("date") == date.fromisoformat(dt)))
            if row.height == 0:
                continue
            pit = pit_shares(shares_hist, dt)
            close = closes.get(dt)
            if pit is None or close is None:
                continue
            calc = pit[1] * close * coef
            actual = float(row["market_cap"][0])
            errs.append((code, dt, abs(calc - actual) / actual * 100))
    if not errs:
        print("无可校验样本")
        return
    import statistics
    vals = [e for _, _, e in errs]
    print(f"校验 {len(errs)} 组：最大 {max(vals):.4f}%，中位 {statistics.median(vals):.4f}%，"
          f"平均 {statistics.mean(vals):.4f}%")
    print(f"误差 <0.01%：{sum(1 for e in vals if e < 0.01)}/{len(vals)}")
    print("说明：送转股窗口（如 2025-06）会出现较大偏差——财报 PIT 只能取"
          "已披露报告期股本，而 FTShare 已用送转后股本；这是 PIT 的正确"
          "行为（不引入未来函数），不是构造错误。")
    for code, dt, err in errs:
        if err >= 0.01:
            print(f"  偏差：{code} {dt} {err:.3f}%")


def build(layout: DataLayout, codes: List[str], coefs: Dict[str, float],
          event_log: SqliteEventLog, start: str, end: str,
          dry_run: bool) -> pl.DataFrame:
    """构造早期市值 → append 到 ftshare_valuation 的不存在分区。"""
    src = TencentDataSource(event_log=event_log, request_interval=0.25, max_retries=2)
    close_fetcher = _tencent_close_fetcher(src)
    # 交易日网格：优先从 raw 12y 缓存取（含 2014~2019 交易日），
    # 回退到 tencent_price L1 表（该表当前最早 2020-11-30）。
    # 只在实际有价量的交易日构造，不造假日数据。
    all_dates: List[str] = []
    raw_12y = layout.raw_dir / "tencent_12y"
    if raw_12y.exists():
        for f in sorted(raw_12y.glob("*.parquet")):
            try:
                d = pl.read_parquet(f, columns=["date"])
                all_dates.extend(str(x) for x in d["date"].to_list())
            except Exception:
                continue
    if not all_dates:
        pipeline = IngestPipeline(layout, event_log=event_log)
        try:
            price = pipeline.load_parquet("tencent_price", start, end)
            all_dates = sorted({str(d) for d in price["date"].to_list()})
        except Exception:
            all_dates = []
    all_dates = sorted(set(d for d in all_dates if start <= d <= end))
    if not all_dates:
        print(f"交易日网格为空（{start}~{end}），无法构造")
        return pl.DataFrame()

    frames = []
    for i, code in enumerate(codes):
        coef = coefs.get(code)
        if coef is None:
            print(f"[build {i+1}/{len(codes)}] {code}: 无系数，跳过")
            continue
        try:
            shares_hist = fetch_sina_shares(code)
        except Exception as exc:
            print(f"[build {i+1}/{len(codes)}] {code}: 股本失败 {str(exc)[:60]}")
            continue
        df = build_market_cap_for_asset(code, shares_hist, close_fetcher, coef, all_dates)
        frames.append(df)
    if not frames:
        print("无构造结果")
        return pl.DataFrame()

    result = pl.concat(frames, how="vertical")
    print(f"构造完成：{result.height} 行, {result['asset'].n_unique()} 只, "
          f"{result['date'].n_unique()} 天, "
          f"{result['date'].min()} ~ {result['date'].max()}")

    if dry_run:
        print("--dry-run：不落盘")
        return result

    from quant_swarm.core.data.parquet_source import ParquetDataSource
    target_dir = layout.source_parquet_dir(TARGET_SOURCE_ID)
    target_dir.mkdir(parents=True, exist_ok=True)
    parquet_src = ParquetDataSource(str(target_dir), event_log=event_log)
    parquet_src.append_partitioned(result, batch_id="constructed_market_cap")
    print(f"已追加 {result.height} 行到 {target_dir}（仅新日期分区）")
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--calibrate", action="store_true", help="重新标定系数")
    parser.add_argument("--verify", action="store_true", help="重叠期数值校验")
    parser.add_argument("--dry-run", action="store_true", help="只算不落盘")
    parser.add_argument("--codes", type=str, default=None)
    parser.add_argument("--start", type=str, default="2014-12-01")
    parser.add_argument("--end", type=str, default="2019-12-31")
    args = parser.parse_args()

    layout = DataLayout().ensure_dirs()
    codes = args.codes.split(",") if args.codes else DEFAULT_CODES
    event_log = SqliteEventLog(str(layout.events_dir / "market_cap_events.db"))

    coefs = _load_coefficients(layout)
    if args.calibrate or not coefs:
        if not coefs:
            print("无系数缓存，先自动标定")
        coefs = calibrate(layout, codes, event_log)

    if args.verify:
        verify(layout, codes, coefs, event_log)
        return 0

    build(layout, codes, coefs, event_log, args.start, args.end, args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())

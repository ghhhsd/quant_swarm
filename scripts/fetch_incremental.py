"""
全市场每日增量拉取 + 融合追加（v6.26 / 路线 B，定时任务 4.1）。

2026-12-22 用户拍板路线 B：所有「补全数据」脚本全量化，删除有全量替代的
30 只脚本，本文件由原 30 只 fused 增量改造为**全市场日更编排入口**：
    1) run_ths_daily.py                  全市场价量基底 market_daily（全量重建）
    2) fetch_ftshare_all.py --incremental --finalize --verify
                                         全市场估值/资金流深度源（解除 END_DATE 写死）
    3) build_valuation_full.py --incremental
                                         统一估值源 valuation_full 追加新分区
    4) build_fused_all.py --incremental --deep-source ftshare_all
                                         全市场融合宽表 fused_all 追加新分区
    5) verify_full_chain()               新分区宽度/关键列/PIT 财务覆盖断言

设计纪律：
- 全程 append_partitioned / 跳过已存在分区，旧分区与既有历史指纹不动；
  残缺分区在写入前被覆盖率断言拒绝，不留占位行阻塞回填。
- 交易日由 baostock 交易日历确认；非交易日直接跳过，不触发任何拉取。
- 瞬时网络错误（含 WinError 10048）自动重试一次，仍失败则记录后停止。
- 保留 --days 入参仅为兼容旧调度命令（不参与全量区间计算）。

用法：
    python scripts/fetch_incremental.py                  # 全量日更（默认当天）
    python scripts/fetch_incremental.py --skip-price     # 价量已最新时跳过步骤1
    python scripts/fetch_incremental.py --dry-run        # 只打印计划与当前状态
"""
from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import polars as pl

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS = _ROOT / "scripts"
_DATA_ROOT = Path("D:/quant_data/parquet")
DEFAULT_MIN_ROWS = 5000
TRANSIENT_MARKERS = (
    "WinError 10048", "10048", "schannel", "timed out", "Timeout",
    "ConnectionResetError", "RemoteDisconnected", "503", "429",
)


def is_trading_day(day: dt.date) -> bool:
    """baostock 交易日历确认（非交易日不拉取）。"""
    import baostock as bs
    lg = bs.login()
    if lg.error_code != "0":
        raise RuntimeError(f"baostock 登录失败: {lg.error_msg}")
    try:
        rs = bs.query_trade_dates(start_date=day.isoformat(),
                                  end_date=day.isoformat())
        rows = []
        while rs.error_code == "0" and rs.next():
            rows.append(rs.get_row_data())
        if not rows:
            raise RuntimeError(f"交易日历无 {day.isoformat()} 记录")
        return rows[0][1] == "1"
    finally:
        bs.logout()


def latest_partition_date(root: Path, source_id: str) -> Optional[dt.date]:
    out_dir = root / source_id
    if not out_dir.exists():
        return None
    dates = []
    for p in out_dir.glob("date=*"):
        try:
            dates.append(dt.date.fromisoformat(p.name.split("=", 1)[1]))
        except ValueError:
            continue
    return max(dates) if dates else None


def read_partition(root: Path, source_id: str, day: dt.date) -> pl.DataFrame:
    p = root / source_id / f"date={day.isoformat()}" / "data.parquet"
    if not p.exists():
        raise FileNotFoundError(f"分区缺失: {p}")
    return pl.read_parquet(p)


def verify_full_chain(root: Path, trade_date: dt.date,
                      min_rows: int = DEFAULT_MIN_ROWS) -> dict:
    """核对全市场链路最新分区：日期、宽度、关键列无空值与 PIT 财务覆盖。

    任何一项不达标抛 RuntimeError（不留残缺分区）。
    """
    tables = ("market_daily", "ftshare_valuation_all",
              "ftshare_capital_flow_all", "valuation_full", "fused_all")
    report = {}
    for name in tables:
        d = latest_partition_date(root, name)
        report[name] = str(d) if d else None

    fused_latest = latest_partition_date(root, "fused_all")
    price_latest = latest_partition_date(root, "market_daily")
    # 同花顺 dump 官方收盘后更新，日更任务当日最多拿到 T-1（Q113）；
    # 允许 fused_all 与价量基底同步，但不允许落后于价量基底。
    effective_target = min(trade_date, price_latest) if price_latest else trade_date
    if price_latest and price_latest < trade_date:
        print(f"[warn] 价量基底 {price_latest} 落后目标交易日 {trade_date}（T+1 预期）")
    if fused_latest is None or fused_latest < effective_target:
        raise RuntimeError(
            f"fused_all 最新分区 {fused_latest} 未达有效目标交易日 "
            f"{effective_target}，各表状态 {report}")
    fused = read_partition(root, "fused_all", fused_latest)
    if fused.height < min_rows:
        raise RuntimeError(
            f"fused_all {fused_latest} 仅 {fused.height} 行 < 全市场下限 {min_rows}，"
            f"判定为残缺分区")
    for col in ("date", "asset", "close", "volume"):
        if col in fused.columns and fused[col].is_null().any():
            raise RuntimeError(f"fused_all {fused_latest} 关键列 {col} 含空值")
    if "roe" in fused.columns and fused["roe"].is_not_null().sum() == 0:
        raise RuntimeError(f"fused_all {fused_latest} 的 PIT 财务列 roe 全空")
    report["fused_all_rows"] = fused.height
    report["fused_all_cols"] = fused.width
    report["roe_nonnull"] = int(fused["roe"].is_not_null().sum()) if "roe" in fused.columns else 0
    return report


def _steps(end: str, min_rows: int, skip_price: bool) -> list[tuple]:
    steps = []
    if not skip_price:
        steps.append(("price", [sys.executable, str(_SCRIPTS / "run_ths_daily.py")]))
    steps.extend([
        ("depth", [sys.executable, str(_SCRIPTS / "fetch_ftshare_all.py"),
                   "--incremental", "--finalize", "--verify", "--end", end]),
        ("valuation", [sys.executable, str(_SCRIPTS / "build_valuation_full.py"),
                       "--incremental"]),
        ("fuse", [sys.executable, str(_SCRIPTS / "build_fused_all.py"),
                  "--incremental", "--deep-source", "ftshare_all",
                  "--min-rows", str(min_rows)]),
    ])
    return steps


def run_step(name: str, cmd: list[str], log_dir: Path,
             retry_transient: bool = True) -> int:
    """执行一步；瞬时错误重试一次，日志落盘。"""
    log_dir.mkdir(parents=True, exist_ok=True)
    for attempt in (1, 2):
        log_path = log_dir / (
            f"full_incremental_{name}.log" if attempt == 1
            else f"full_incremental_{name}_retry.log"
        )
        t0 = time.time()
        with log_path.open("w", encoding="utf-8") as fh:
            proc = subprocess.run(cmd, cwd=str(_ROOT), stdout=fh,
                                  stderr=subprocess.STDOUT)
        tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
        if proc.returncode == 0:
            print(f"[{name}] OK ({time.time() - t0:.1f}s) -> {log_path}", flush=True)
            return 0
        transient = any(m in tail for m in TRANSIENT_MARKERS)
        print(f"[warn] [{name}] 退出码 {proc.returncode}，瞬时={transient}，"
              f"第 {attempt} 次；尾部: {tail[-400:]}", flush=True)
        if retry_transient and transient and attempt == 1:
            continue
        return proc.returncode
    return 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=10,
                    help="兼容旧调度参数；路线 B 全量日更不使用该值")
    ap.add_argument("--end", default=None, help="目标交易日 YYYY-MM-DD，默认当天")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-price", action="store_true",
                    help="market_daily 已最新时跳过全量价量重建")
    ap.add_argument("--only", default=None,
                    help="仅执行指定步骤（逗号分隔：price,depth,valuation,fuse）")
    ap.add_argument("--min-rows", type=int, default=DEFAULT_MIN_ROWS)
    ap.add_argument("--root", type=Path, default=_DATA_ROOT)
    args = ap.parse_args()

    end = dt.date.fromisoformat(args.end) if args.end else dt.date.today()
    if not args.dry_run and not is_trading_day(end):
        print(f"{end} 非交易日，跳过全量日更")
        return 0

    before = {t: str(latest_partition_date(args.root, t)) for t in
              ("market_daily", "ftshare_valuation_all",
               "ftshare_capital_flow_all", "valuation_full", "fused_all")}
    print(f"[plan] 目标交易日 {end}，增量前分区: {before}", flush=True)
    steps = _steps(end.strftime("%Y%m%d"), args.min_rows, args.skip_price)
    if args.only:
        selected = {s.strip() for s in args.only.split(",")}
        steps = [(n, c) for n, c in steps if n in selected]
    if args.dry_run:
        for name, cmd in steps:
            print(f"  - {name}: {' '.join(cmd)}")
        return 0

    log_dir = _ROOT / ".workbuddy" / "memory" / "automations" / \
        "f8dfbce6-f79b-4736-9b34-e32e93334fff"
    for name, cmd in steps:
        rc = run_step(name, cmd, log_dir)
        if rc != 0:
            print(f"[stop] {name} 失败 (rc={rc})，停止后续步骤", flush=True)
            return rc
    report = verify_full_chain(args.root, end, args.min_rows)
    print(f"[verify] 全量链路核对通过: {report}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

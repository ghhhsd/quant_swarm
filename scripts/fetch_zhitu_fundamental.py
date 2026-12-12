"""
批量拉取智兔财报 PIT（30 只）写 raw 缓存，补齐 2014~2021 前 6 年缺口。

背景（v6.3 续，2026-11-30）：
- fused 主表的 roe/gross_margin/yoy_revenue_growth 只来自旧 baostock（2020 起），
  前 6 年（2014~2021）全空，导致 roe_rank_60/gross_margin_rank_60/
  revenue_growth_rank_60 三个质量/成长因子在 12 年面板里只有 6 年有效。
- 智兔 /hs/fin/ratios/{code}.SH 一次返回全历史（600519 达 2007 起、85 期），
  带 plrq 真实披露日 + jqjzcsyl(加权ROE)/mlv(毛利率)/zyyrsrzz(营收增速)，
  口径与东财 XSMLL/ROEJQ/TOTALOPERATEREVETZ 逐项一致（§31 已对拍）。

用法：
    python scripts/fetch_zhitu_fundamental.py            # 拉 30 只财报
    python scripts/fetch_zhitu_fundamental.py --codes 600519,000725
"""
import argparse
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC in sys.path:
    sys.path.remove(_SRC)
sys.path.insert(0, _SRC)

from quant_swarm.core.data import DataLayout
from quant_swarm.core.data.zhitu_source import ZhituDataSource
from quant_swarm.core.event_log import SqliteEventLog

DEFAULT_CODES = [
    "300308", "300502", "688825", "688256", "300750", "300394",
    "688981", "002384", "300476", "601138", "002463", "603986",
    "300059", "601899", "688012", "600183", "688347", "000725",
    "688041", "688008", "688498", "002475", "002242", "002371",
    "600036", "300604", "603259", "600487", "600519", "600410",
]

RAW_KIND = "zhitu_12y"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", type=str, default=None)
    ap.add_argument("--years", type=float, default=12)
    ap.add_argument("--interval", type=float, default=0.25)
    ap.add_argument("--force", action="store_true", help="覆盖已有缓存重新拉")
    args = ap.parse_args()

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "fetch_zhitu_fundamental_events.db"))
    fund_dir = layout.raw_dir / RAW_KIND / "fundamental"
    fund_dir.mkdir(parents=True, exist_ok=True)

    codes = (args.codes.split(",") if args.codes else DEFAULT_CODES)
    src = ZhituDataSource(request_interval=args.interval,
                          event_log=event_log)
    fetched = failed = skipped = 0
    for i, code in enumerate(codes):
        fcache = fund_dir / f"{code}.parquet"
        if fcache.exists() and not args.force:
            skipped += 1
            continue
        try:
            fund = src.load_fundamental_series([code], years=args.years)
            if fund.height:
                fund.write_parquet(fcache)
                fetched += 1
                print(f"[{i+1}/{len(codes)}] {code}: {fund.height} 期 "
                      f"({fund['date'].min()} ~ {fund['date'].max()})")
            else:
                print(f"[{i+1}/{len(codes)}] {code}: 空")
        except Exception as exc:
            msg = str(exc)[:120]
            print(f"[{i+1}/{len(codes)}] {code}: 失败 {msg}")
            if any(k in msg for k in ("额度用尽", "证书无效", "频率超限")):
                print("证书/额度错误，停止本轮")
                break
            failed += 1
    print(f"[done] 新增 {fetched}，跳过 {skipped}，失败 {failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""
12 年历史补拉编排（v5.13，定时任务 4.2）。

目标：在额度限制内，把各源历史尽量补到 12 年（约 2014 年起），
全字段尽量拉（价量/估值/财报/资金流）。

设计要点：
- 复用已有脚本的分段/断点续拉能力，不重写拉取逻辑：
  * 价量     → TencentDataSource（自动分段 ≤700 自然日，无日额度）
  * 估值/财报 → BaostockDataSource（全历史，无硬额度）
  * 市值/资金流 → FTShareDataSource（分页，按 MCP key 额度）
  * 资金流   → EastmoneyFlowDataSource（120 天硬上限，仅能补最近 120 天）
- 断点续拉：每个源独立 raw 缓存，失败/额度耗尽时已缓存数据不丢，
  下次运行自动续拉。因此"每天跑一点"天然实现"额度内尽量补"。
- 12 年目标：约 2014-01-01 起。各源实际能补多远取决于数据源自身
  历史深度与额度，脚本尽力而为，不强制。

用法：
    python scripts/fetch_12y_history.py                 # 拉全部四类，目标 12 年
    python scripts/fetch_12y_history.py --years 12      # 目标年限（默认 12）
    python scripts/fetch_12y_history.py --kind price    # 只补价量
    python scripts/fetch_12y_history.py --kind all --fetch-only  # 只拉不落盘
"""
import argparse
import sys
import time
from datetime import date, timedelta

import polars as pl

from quant_swarm.core.data import DataLayout, IngestPipeline
from quant_swarm.core.data.tencent_source import TencentDataSource
from quant_swarm.core.data.baostock_source import BaostockDataSource
from quant_swarm.core.data.ftshare_source import FTShareDataSource
from quant_swarm.core.data.eastmoney_flow_source import EastmoneyFlowDataSource
from quant_swarm.core.event_log import SqliteEventLog

DEFAULT_CODES = [
    "300308", "300502", "688825", "688256", "300750", "300394",
    "688981", "002384", "300476", "601138", "002463", "603986",
    "300059", "601899", "688012", "600183", "688347", "000725",
    "688041", "688008", "688498", "002475", "002242", "002371",
    "600036", "300604", "603259", "600487", "600519", "600410",
]

KINDS = ["price", "valuation", "fundamental", "flow"]


def _target_start(years: int) -> str:
    """目标起始日（约 years 年前）。"""
    return (date.today() - timedelta(days=int(years * 365.25))).isoformat()


def fetch_price(codes, years, layout, fetch_only, event_log,
                interval=0.8) -> int:
    """价量（腾讯）：自动分段，断点续拉。"""
    raw_dir = layout.raw_dir / "tencent_12y"
    raw_dir.mkdir(parents=True, exist_ok=True)
    src = TencentDataSource(request_interval=interval, max_retries=2,
                           event_log=event_log)
    fetched = failed = 0
    for i, code in enumerate(codes):
        cache = raw_dir / f"{code}.parquet"
        if cache.exists():
            continue
        try:
            # v5.14：统一用 hfq 后复权。qfq 等差前复权在 600519/600036 等
            # 高分红老股的 2014~2018 段会出现负价（实测 open 最小 -207），
            # 导致负价断言失败、这 5 只永远补不进来；hfq 实测无负价且
            # returns 正常。hfq/qfq 非恒定比例，故全量统一口径。
            df = src.load_history([code], years=years, adjust="hfq")
        except Exception as exc:
            msg = str(exc)[:100]
            print(f"[price {i+1}/{len(codes)}] {code}: 失败 {msg}")
            failed += 1
            if "501" in msg or "均不可用" in msg:
                # v5.14：WAF 风控是短时限流（实测约 1 分钟恢复），
                # 不应终止整轮导致后续股票全跳过；退避后继续下一只，
                # 本轮未拿到的下一轮由断点续拉自然补上。
                print("  风控/限流，退避后继续下一只（下一轮断点续拉补）")
                time.sleep(5)
                continue
            continue
        if df.height == 0:
            continue
        df.write_parquet(cache)
        fetched += 1
    print(f"[price] 本轮缓存 {fetched}，失败 {failed}")
    return 0


def fetch_valuation(codes, years, layout, fetch_only, event_log,
                    interval=0.6) -> int:
    """估值（baostock）：turnover/pe/pb/ps，全历史。"""
    raw_dir = layout.raw_dir / "baostock_val_12y"
    raw_dir.mkdir(parents=True, exist_ok=True)
    src = BaostockDataSource(event_log=event_log)
    fetched = failed = 0
    for i, code in enumerate(codes):
        cache = raw_dir / f"{code}.parquet"
        if cache.exists():
            continue
        try:
            df = src.load_history_series([code], years=years)
        except Exception as exc:
            print(f"[valuation {i+1}/{len(codes)}] {code}: 失败 {str(exc)[:80]}")
            failed += 1
            continue
        if df.height == 0:
            continue
        df.write_parquet(cache)
        fetched += 1
    print(f"[valuation] 本轮缓存 {fetched}，失败 {failed}")
    return 0


def fetch_fundamental(codes, years, layout, fetch_only, event_log) -> int:
    """财报（baostock）：roe/gross_margin/营收增速，季频 PIT。"""
    raw_dir = layout.raw_dir / "baostock_fund_12y"
    raw_dir.mkdir(parents=True, exist_ok=True)
    src = BaostockDataSource(event_log=event_log)
    fetched = failed = 0
    for i, code in enumerate(codes):
        cache = raw_dir / f"{code}.parquet"
        if cache.exists():
            continue
        try:
            df = src.load_fundamental_series([code], years=years)
        except Exception as exc:
            print(f"[fundamental {i+1}/{len(codes)}] {code}: 失败 {str(exc)[:80]}")
            failed += 1
            continue
        if df.height == 0:
            continue
        df.write_parquet(cache)
        fetched += 1
    print(f"[fundamental] 本轮缓存 {fetched}，失败 {failed}")
    return 0


def fetch_flow(codes, years, layout, fetch_only, event_log,
               interval=0.4) -> int:
    """资金流：FTShare（703 天）+ 东财（120 天上限）。尽力而为。"""
    raw_dir = layout.raw_dir / "flow_12y"
    raw_dir.mkdir(parents=True, exist_ok=True)
    # FTShare 资金流（约 2 年深度）
    src = FTShareDataSource(request_interval=interval, event_log=event_log)
    start = _target_start(max(years, 3)).replace("-", "")
    fetched = failed = 0
    for i, code in enumerate(codes):
        cache = raw_dir / f"ft_{code}.parquet"
        if cache.exists():
            continue
        try:
            df = src.load_history([code], kind="flow", start=start,
                                  end=date.today().strftime("%Y%m%d"))
        except Exception as exc:
            print(f"[flow ft {i+1}/{len(codes)}] {code}: 失败 {str(exc)[:80]}")
            failed += 1
            continue
        if df.height == 0:
            continue
        df.write_parquet(cache)
        fetched += 1
    print(f"[flow] FTShare 本轮缓存 {fetched}，失败 {failed}（东财 120 天上限"
          f"由增量脚本覆盖）")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--years", type=int, default=12)
    parser.add_argument("--kind", choices=KINDS + ["all"], default="all")
    parser.add_argument("--codes", type=str, default=None)
    parser.add_argument("--fetch-only", action="store_true")
    args = parser.parse_args()

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "fetch_12y_history_events.db"))
    codes = args.codes.split(",") if args.codes else DEFAULT_CODES
    kinds = KINDS if args.kind == "all" else [args.kind]

    print(f"12 年历史补拉：目标 {args.years} 年（{_target_start(args.years)} 起），"
          f"{len(codes)} 只，kinds={kinds}")

    for kind in kinds:
        if kind == "price":
            fetch_price(codes, args.years, layout, args.fetch_only,
                        event_log)
        elif kind == "valuation":
            fetch_valuation(codes, args.years, layout, args.fetch_only,
                            event_log)
        elif kind == "fundamental":
            fetch_fundamental(codes, args.years, layout, args.fetch_only,
                              event_log)
        elif kind == "flow":
            fetch_flow(codes, args.years, layout, args.fetch_only,
                       event_log)

    # v5.14：市值构造（新浪股本 × 不复权价），补 ftshare_valuation 的
    # 2014~2019 早期分区。系数已缓存则复用，无缓存时自动标定。
    # 仅在 all 且非 fetch-only 时执行，避免单 kind 调试误触发。
    if args.kind == "all" and not args.fetch_only:
        print("\n[marketcap] 构造历史市值（2014~2019）...")
        try:
            from pathlib import Path
            script_dir = str(Path(__file__).resolve().parent)
            if script_dir not in sys.path:
                sys.path.insert(0, script_dir)
            from build_market_cap import (
                _load_coefficients, build, calibrate,
            )
            from quant_swarm.core.event_log import SqliteEventLog
            event_log = SqliteEventLog(str(layout.events_dir / "market_cap_events.db"))
            coefs = _load_coefficients(layout)
            if not coefs:
                coefs = calibrate(layout, codes, event_log)
            if coefs:
                start = _target_start(args.years)
                end = (date.today().replace(month=1, day=1)
                       - timedelta(days=1)).isoformat()
                build(layout, codes, coefs, event_log, start, end, False)
        except Exception as exc:
            print(f"[marketcap] 构造失败（不影响其它源）：{str(exc)[:120]}")

    print("\n说明：各源 raw 缓存已断点续拉；全部缓存齐全后，用 "
          "scripts/fuse_sources.py 重新融合落盘（或等下一轮自动补全）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

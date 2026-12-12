"""
FTShare 历史序列拉取 + 落盘脚本（v5.11）。

两阶段（与 fetch_tencent_history.py / fetch_history_series.py 一致）：
  阶段1 拉取：逐只拉，成功即存 raw/ftshare_<kind>/<code>.parquet（断点续拉）
  阶段2 落盘：全部齐全后合并成一张表，一次性 write_partitioned 落 L1
              （分区不可变 → 同一 source_id 的所有股票必须一次写入）

FTShare 是随用随查代理，本脚本只做一次性导入，不做运行时直连。
API key 从 ~/.workbuddy/mcp.json 读取（FTSHARE_API_KEY）。

用法：
    python scripts/fetch_ftshare_series.py --kind all
    python scripts/fetch_ftshare_series.py --kind valuation --codes 600519
    python scripts/fetch_ftshare_series.py --kind all --fetch-only
    python scripts/fetch_ftshare_series.py --kind all --finalize

L1 source_id：
    valuation → ftshare_valuation（market_cap/pe_ratio/pb_ratio/ps_ratio）
    flow      → ftshare_capital_flow（main_net_inflow）
"""
import argparse
import sys
import time
from pathlib import Path
from typing import List

import polars as pl

from quant_swarm.core.data import DataLayout, IngestPipeline, FTShareDataSource
from quant_swarm.core.event_log import SqliteEventLog


DEFAULT_CODES = [
    "300308", "300502", "688825", "688256", "300750", "300394",
    "688981", "002384", "300476", "601138", "002463", "603986",
    "300059", "601899", "688012", "600183", "688347", "000725",
    "688041", "688008", "688498", "002475", "002242", "002371",
    "600036", "300604", "603259", "600487", "600519", "600410",
]

# kind → (raw 子目录, L1 source_id)
KIND_SPECS = {
    "valuation": ("ftshare_valuation", "ftshare_valuation"),
    "flow": ("ftshare_flow", "ftshare_capital_flow"),
}


def fetch_phase(kind: str, codes: List[str], years: float,
                layout: DataLayout, source: FTShareDataSource,
                start: str, end: str) -> List[str]:
    """阶段1：逐只拉取并缓存到 raw/ftshare_<kind>/。"""
    raw_dir = layout.raw_dir / KIND_SPECS[kind][0]
    raw_dir.mkdir(parents=True, exist_ok=True)
    fetched, failed, cached = 0, [], 0
    for i, code in enumerate(codes):
        cache = raw_dir / f"{code}.parquet"
        if cache.exists():
            cached += 1
            print(f"[{kind} {i + 1}/{len(codes)}] {code}: 已缓存，跳过")
            continue
        for attempt in range(3):
            try:
                df = source.load_history(
                    [code], kind=kind, start=start, end=end,
                )
                break
            except Exception as exc:
                msg = str(exc)[:120]
                if attempt == 2:
                    print(f"[{kind} {i + 1}/{len(codes)}] {code}: 失败 {msg}")
                    failed.append(code)
                    df = None
                else:
                    print(f"[{kind} {i + 1}/{len(codes)}] {code}: 重试 "
                          f"{attempt + 1}/3 ({msg})")
                    time.sleep(2 ** attempt)
        if df is None or df.height == 0:
            continue
        df.write_parquet(cache)
        fetched += 1
        stats = source.last_stats.to_dict() if source.last_stats else {}
        print(f"[{kind} {i + 1}/{len(codes)}] {code}: 缓存 {df.height} 行 "
              f"({stats.get('date_min')} ~ {stats.get('date_max')})")
    print(f"[{kind}] 阶段1完成：新缓存 {fetched}，已有 {cached}，失败 {len(failed)}")
    return failed


def finalize_phase(kind: str, layout: DataLayout, event_log) -> int:
    """阶段2：合并 raw 缓存 → 一次性落 L1。"""
    raw_dir = layout.raw_dir / KIND_SPECS[kind][0]
    source_id = KIND_SPECS[kind][1]
    files = sorted(raw_dir.glob("*.parquet"))
    if not files:
        print(f"[{kind}] raw 缓存为空，无法落盘")
        return 1
    frames = [pl.read_parquet(f) for f in files]
    df = (
        pl.concat(frames, how="vertical")
        .sort(["date", "asset"])
        .unique(subset=["date", "asset"], keep="last")
    )
    print(f"[{kind}] 合并 {len(frames)} 只 → {df.height} 行, "
          f"{df['asset'].n_unique()} 只, {df['date'].n_unique()} 天")

    pipeline = IngestPipeline(layout, event_log=event_log)
    result = pipeline.ingest_dataframe(
        df, source_id=source_id, batch_id=f"{source_id}_full",
    )
    print(f"[{kind}] 落盘完成：", result.to_dict())
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--kind", choices=list(KIND_SPECS) + ["all"],
                        default="all")
    parser.add_argument("--codes", type=str, default=None)
    parser.add_argument("--years", type=float, default=6.0)
    parser.add_argument("--start", type=str, default=None,
                        help="起始日 YYYYMMDD（优先于 --years）")
    parser.add_argument("--end", type=str, default=None,
                        help="结束日 YYYYMMDD（默认今天）")
    parser.add_argument("--interval", type=float, default=0.4,
                        help="请求间隔（秒）")
    parser.add_argument("--fetch-only", action="store_true")
    parser.add_argument("--finalize", action="store_true")
    args = parser.parse_args()

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "fetch_ftshare_series_events.db"))
    codes = args.codes.split(",") if args.codes else DEFAULT_CODES
    kinds = list(KIND_SPECS) if args.kind == "all" else [args.kind]

    if args.finalize:
        for kind in kinds:
            rc = finalize_phase(kind, layout, event_log)
            if rc != 0:
                return rc
        return 0

    source = FTShareDataSource(request_interval=args.interval,
                              event_log=event_log)
    for kind in kinds:
        failed = fetch_phase(kind, codes, args.years, layout,
                             source, args.start, args.end)
        if args.fetch_only:
            continue
        raw_dir = layout.raw_dir / KIND_SPECS[kind][0]
        cached = {f.stem for f in raw_dir.glob("*.parquet")}
        if not failed and cached.issuperset(set(codes)):
            print(f"[{kind}] 全部拉取完成，落盘 L1：")
            rc = finalize_phase(kind, layout, event_log)
            if rc != 0:
                return rc
        else:
            print(f"[{kind}] 缓存 {len(cached)}/{len(codes)} 只，尚未齐全；"
                  f"待全部缓存后运行 --finalize 落盘（重跑自动续拉）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

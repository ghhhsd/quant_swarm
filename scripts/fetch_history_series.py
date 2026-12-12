"""
历史序列拉取 + 落盘脚本（v5.10，腾讯日线模式的通用版）。

补齐腾讯日线缺失的三类历史序列：
  --kind daily        baostock 日线扩展（pre_close/amount/turnover/估值）
  --kind fundamental  baostock 财报（pubDate PIT：roe/gross_margin/营收增速）
  --kind flow         东财历史资金流（main_net_inflow 主力净流入）
  --kind all          以上三类依次处理

两阶段设计（与 fetch_tencent_history.py 一致）：
  阶段1 拉取：逐只拉，成功即存 raw/<kind>/<code>.parquet（断点续拉）
  阶段2 落盘：全部拉完后合并成一张表，一次性 write_partitioned 落 L1
              （分区不可变 → 同一 source_id 的所有股票必须一次写入）

用法：
    python scripts/fetch_history_series.py --kind all
    python scripts/fetch_history_series.py --kind daily --codes 600519,000001
    python scripts/fetch_history_series.py --kind all --finalize

关键约束：
1. baostock 财报用 pubDate 做 PIT（date = announce_date = pubDate）。
2. baostock turn 是百分比 → ÷100 转小数。
3. 东财 f52 是主力净流入（元），f62 是收盘价，只取 f52。
4. 分区不可变：若某类缓存不全，不落盘；重跑本命令自动续拉。
"""
import argparse
import bisect
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Tuple

import polars as pl

from quant_swarm.core.data import DataLayout, IngestPipeline
from quant_swarm.core.data.baostock_source import BaostockDataSource
from quant_swarm.core.data.eastmoney_flow_source import EastmoneyFlowDataSource
from quant_swarm.core.event_log import SqliteEventLog


DEFAULT_CODES = [
    "300308", "300502", "688825", "688256", "300750", "300394",
    "688981", "002384", "300476", "601138", "002463", "603986",
    "300059", "601899", "688012", "600183", "688347", "000725",
    "688041", "688008", "688498", "002475", "002242", "002371",
    "600036", "300604", "603259", "600487", "600519", "600410",
]

# kind → (raw 子目录, L1 source_id, 拉取函数)
KIND_SPECS = {
    "daily": ("baostock_daily", "baostock_valuation"),
    # v5.10 修正：财报 pubDate 约 30% 落在非交易日，直接 join 会丢失。
    # 用 _pit 版本把 date 对齐到 pubDate 之后首个交易日；announce_date
    # 仍保留真实披露日做 PIT 审计。旧 baostock_fundamental 目录保留不覆盖
    # （分区级不可变）。
    "fundamental": ("baostock_fundamental", "baostock_fundamental_pit"),
    "flow": ("eastmoney_flow", "eastmoney_capital_flow"),
}


def _fetch_one(kind: str, code: str, years: float,
               sources: Dict[str, object]) -> pl.DataFrame:
    if kind == "daily":
        return sources[kind].load_history_series([code], years=years)
    if kind == "fundamental":
        return sources[kind].load_fundamental_series([code], years=years)
    if kind == "flow":
        return sources[kind].load_history([code], years=years)
    raise ValueError(f"未知 kind: {kind}")


def fetch_phase(kind: str, codes: List[str], years: float,
                layout: DataLayout, sources: Dict[str, object]):
    """阶段1：逐只拉取并缓存到 raw/<kind>/。"""
    raw_dir = layout.raw_dir / KIND_SPECS[kind][0]
    raw_dir.mkdir(parents=True, exist_ok=True)
    fetched, failed, cached = 0, [], 0
    for i, code in enumerate(codes):
        cache = raw_dir / f"{code}.parquet"
        if cache.exists():
            cached += 1
            print(f"[{kind} {i+1}/{len(codes)}] {code}: 已缓存，跳过")
            continue
        try:
            df = _fetch_one(kind, code, years, sources)
        except Exception as exc:
            msg = str(exc)[:120]
            print(f"[{kind} {i+1}/{len(codes)}] {code}: 失败 {msg}")
            failed.append(code)
            # baostock 登录失效 / 网络连续失败 → 停止本轮
            if "登录失败" in msg or "均不可用" in msg:
                print("  数据源不可用，停止本轮（已缓存数据安全）")
                break
            continue
        if df.height == 0:
            print(f"[{kind} {i+1}/{len(codes)}] {code}: 无数据")
            continue
        df.write_parquet(cache)
        fetched += 1
        print(f"[{kind} {i+1}/{len(codes)}] {code}: 缓存 {df.height} 行")
    print(f"[{kind}] 阶段1完成：本轮新缓存 {fetched}，已有 {cached}，"
          f"失败 {len(failed)}")
    return failed


def _align_disclosure_to_trading_days(df: pl.DataFrame,
                                     layout: DataLayout) -> pl.DataFrame:
    """把财报 date（pubDate）对齐到 ≥pubDate 的首个交易日。

    announce_date 保持真实 pubDate 不变（PIT 审计用）；只有用于面板 join
    的 date 被平移到交易日。若 pubDate 晚于最后一个交易日（未来披露），
    丢弃该行——它还没进入可得数据集。
    """
    price_dir = layout.source_parquet_dir("tencent_price")
    trading = sorted(
        pl.read_parquet(str(price_dir / "*/data.parquet"))["date"]
        .unique().to_list()
    )
    if not trading:
        return df.head(0)
    date_map = {}
    for pub in df["date"].unique().to_list():
        idx = bisect.bisect_left(trading, pub)
        if idx < len(trading):
            date_map[pub] = trading[idx]
    if not date_map:
        return df.head(0)
    return (
        df.with_columns(
            pl.col("date").replace_strict(date_map, default=None)
            .alias("_aligned_date")
        )
        .filter(pl.col("_aligned_date").is_not_null())
        .with_columns(pl.col("_aligned_date").alias("date"))
        .drop("_aligned_date")
    )


def finalize_phase(kind: str, layout: DataLayout, event_log) -> int:
    """阶段2：合并 raw 缓存 → 一次性落 L1。"""
    raw_dir = layout.raw_dir / KIND_SPECS[kind][0]
    source_id = KIND_SPECS[kind][1]
    files = sorted(raw_dir.glob("*.parquet"))
    if not files:
        print(f"[{kind}] raw 缓存为空，无法落盘")
        return 1
    frames = [pl.read_parquet(f) for f in files]
    df = pl.concat(frames, how="vertical")
    if kind == "fundamental":
        df = _align_disclosure_to_trading_days(df, layout)
    df = df.sort(["date", "asset", "announce_date"]
                 if "announce_date" in df.columns else ["date", "asset"]
                 ).unique(subset=["date", "asset"], keep="last")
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
    parser.add_argument("--interval", type=float, default=0.6,
                        help="东财请求间隔（秒）")
    parser.add_argument("--finalize", action="store_true",
                        help="只做阶段2：合并已缓存数据落盘")
    parser.add_argument("--fetch-only", action="store_true",
                        help="只做阶段1：拉缓存但不落盘（用于试探/部分目标）")
    args = parser.parse_args()

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "fetch_history_series_events.db"))
    codes = args.codes.split(",") if args.codes else DEFAULT_CODES
    kinds = list(KIND_SPECS) if args.kind == "all" else [args.kind]

    if args.finalize:
        for kind in kinds:
            rc = finalize_phase(kind, layout, event_log)
            if rc != 0:
                return rc
        return 0

    sources: Dict[str, object] = {}
    if any(k in ("daily", "fundamental") for k in kinds):
        sources["daily"] = BaostockDataSource(event_log=event_log)
        sources["fundamental"] = sources["daily"]
    if "flow" in kinds:
        sources["flow"] = EastmoneyFlowDataSource(
            request_interval=args.interval, event_log=event_log,
        )

    for kind in kinds:
        failed = fetch_phase(kind, codes, args.years, layout, sources)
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

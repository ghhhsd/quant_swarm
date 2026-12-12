"""
全历史后复权面板 market_daily_full（2010 起）。

组成：
- 2010-01-01 ~ 2016-12-31：scripts/fetch_ths_early_history.py 批量回补的不复权日线
- 2016-12-05 ~ 2026-12-03：market_daily 的 raw_close 与 OHLCV
- 复权因子：同花顺 adjustment-factors dump（全历史，最早 1991-02-25）

两段数据都取不复权价，再用自研 core/data/adjust.py 在整个 2010~2026 窗口
一次性生成 bqfq 因子。这样跨 2016-12-05 边界的价格水平连续，
避免直接拼接两段不同起点的后复权序列产生台阶。

用法：
    python scripts/build_market_daily_full.py --dry-run
    python scripts/build_market_daily_full.py
"""
import argparse
import json
import sys
from pathlib import Path

import polars as pl

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from quant_swarm.core.data.adjust import apply_adjust, build_factors  # noqa: E402
from quant_swarm.core.data import DataLayout  # noqa: E402
from quant_swarm.core.data.parquet_source import ParquetDataSource  # noqa: E402
from quant_swarm.core.event_log import SqliteEventLog  # noqa: E402

EARLY_DIR = Path(r"D:\quant_data\raw\ths_early_history")
DUMP_DIR = Path(r"D:\quant_data\raw\ths_dump\2026-12-04")
OUT_ID = "market_daily_full"
CST_OFFSET_MS = 8 * 3600 * 1000
PRICE_COLS = ["date", "asset", "open", "high", "low", "close", "volume", "amount"]
OUT_COLS = ["date", "asset", "open", "high", "low", "close",
            "raw_close", "volume", "amount", "pre_close", "returns"]


def load_early() -> pl.DataFrame:
    parts = sorted(EARLY_DIR.glob("part_*.parquet"))
    if not parts:
        raise SystemExit(f"缺少早期回补数据：{EARLY_DIR}")
    return pl.read_parquet([str(p) for p in parts]).select(PRICE_COLS)


def load_recent(layout: DataLayout) -> pl.DataFrame:
    p = layout.source_parquet_dir("market_daily") / "date=*/*.parquet"
    return (
        pl.scan_parquet(str(p))
        .select([
            "date", "asset", "open", "high", "low",
            pl.col("raw_close").alias("close"),
            "volume", "amount",
        ])
        .collect()
    )


def load_events() -> pl.DataFrame:
    src = DUMP_DIR / "adjustment-factors.parquet"
    return (
        pl.scan_parquet(str(src))
        .select([
            pl.col("thscode").alias("asset"),
            ((pl.col("ex_date_ms") + CST_OFFSET_MS) // 86_400_000).cast(pl.Date).alias("ex_date"),
            "dividend_per_share", "per_share_bonus",
            "allotment_ratio", "allotment_price",
        ])
        .collect()
    )


def build(prices: pl.DataFrame, events: pl.DataFrame) -> tuple[pl.DataFrame, dict]:
    raw = prices.rename({"close": "raw_close"})
    base = prices.select(["date", "asset", "close"])
    factors, stats = build_factors(base, events, method="bqfq")
    adj = apply_adjust(prices, factors)
    adj = (
        adj.sort(["asset", "date"])
        .with_columns(pl.col("close").shift(1).over("asset").alias("pre_close"))
        .with_columns(
            pl.when(pl.col("pre_close").is_not_null() & (pl.col("pre_close") > 0))
            .then(pl.col("close") / pl.col("pre_close") - 1.0)
            .otherwise(None)
            .alias("returns")
        )
    )
    adj = adj.join(raw.select(["date", "asset", "raw_close"]),
                   on=["date", "asset"], how="left")
    meta = {
        "rows": adj.height,
        "assets": adj["asset"].n_unique(),
        "days": adj["date"].n_unique(),
        "date_min": str(adj["date"].min()),
        "date_max": str(adj["date"].max()),
        "events_in": stats.events_in,
        "events_used": stats.events_used,
        "events_skipped": stats.events_skipped,
    }
    return adj.select(OUT_COLS), meta


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    early = load_early()
    recent = load_recent(DataLayout())
    # 重叠区间以 market_daily 为准（它来自官方 dump，口径已对拍过）
    prices = (
        pl.concat([recent, early])
        .unique(subset=["date", "asset"], keep="first")
        .sort(["date", "asset"])
    )
    events = load_events()
    print(f"[in] 早期 {early.height} + 近期 {recent.height} -> 去重后 {prices.height} 行")
    print(f"[in] 复权事件 {events.height} 条")
    if args.dry_run:
        print(prices.select(
            pl.col("date").min().alias("min"), pl.col("date").max().alias("max"),
            pl.col("asset").n_unique().alias("assets")))
        return 0

    adj, meta = build(prices, events)
    print(f"[build] {meta}")

    layout = DataLayout().ensure_dirs()
    out = layout.source_parquet_dir(OUT_ID)
    event_log = SqliteEventLog(
        str(layout.events_dir / "market_daily_full_events.db"))
    source = ParquetDataSource(str(out), event_log=event_log)
    years = sorted(adj.select(pl.col("date").dt.year().alias("y"))
                   .unique()["y"].to_list())
    for i, y in enumerate(years):
        chunk = adj.filter(pl.col("date").dt.year() == y)
        if i == 0:
            source.write_partitioned(chunk, batch_id=f"{OUT_ID}_full")
        else:
            source.append_partitioned(chunk, batch_id=f"{OUT_ID}_full")
        print(f"[{i+1}/{len(years)}] {y}: {chunk.height} 行")

    (out / "manifest.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

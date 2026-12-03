"""由同花顺 dump 构建全市场日线基底 market_daily（v6.24）。

目标：把截面宽度从 fused 的 30 只扩到全市场约 5,583 只，且口径统一、可审计。

输入（fetch_ths_dump.py 落盘）：
    daily-k.parquet              全市场约 10 年日K（未复权）
    adjustment-factors.parquet   全市场复权事件（全历史）

输出：
    {out}/date=YYYY-MM-DD/data.parquet + _SUCCESS
    列：date asset open high low close volume amount pre_close returns

关键设计：
1. **统一后复权（bqfq）**。10 年滚动窗口下，窗口起点之前的事件算不出前收盘价，
   前复权无法自洽重建；后复权只依赖窗口内已发生事件。两者收益率等价。
   因此本表 close 是后复权价，绝对水平高于原始价，用于算因子与收益率；
   展示原始价请用 raw_close（保留不复权收盘）。
2. volume 单位为股、amount 单位为元，与项目契约一致，不做换算。
3. date 由 date_ms 还原，必须 +8h —— date_ms 是 Asia/Shanghai 零点，
   直接整除会整体早一天（历史上踩过，误判成数据错位）。
4. 分区保留 date 列，与 fused 现有格式一致。

用法：
    python scripts/build_market_daily.py
    python scripts/build_market_daily.py --force --out D:\\quant_data\\parquet\\market_daily
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import polars as pl

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from quant_swarm.core.data.adjust import apply_adjust, build_factors  # noqa: E402

CST_OFFSET_MS = 8 * 3600 * 1000
DEFAULT_DUMP_DIR = Path(r"D:\quant_data\raw\ths_dump\2026-12-04")
DEFAULT_OUT = Path(r"D:\quant_data\parquet\market_daily")

OUT_COLS = ["date", "asset", "open", "high", "low", "close",
            "raw_close", "volume", "amount", "pre_close", "returns"]


def load_prices(dump_dir: Path) -> pl.DataFrame:
    """同花顺日K -> 契约长表（不复权）。"""
    src = dump_dir / "daily-k.parquet"
    if not src.exists():
        raise SystemExit(f"缺少 {src}，先跑 scripts/fetch_ths_dump.py")
    return (
        pl.scan_parquet(str(src))
        .select([
            pl.col("thscode").alias("asset"),
            ((pl.col("date_ms") + CST_OFFSET_MS) // 86_400_000).cast(pl.Date).alias("date"),
            pl.col("open_price").alias("open"),
            pl.col("high_price").alias("high"),
            pl.col("low_price").alias("low"),
            pl.col("close_price").alias("close"),
            pl.col("volume"),
            pl.col("turnover").alias("amount"),
        ])
        .collect()
    )


def load_events(dump_dir: Path) -> pl.DataFrame:
    src = dump_dir / "adjustment-factors.parquet"
    if not src.exists():
        raise SystemExit(f"缺少 {src}")
    return (
        pl.scan_parquet(str(src))
        .select([
            pl.col("thscode").alias("asset"),
            ((pl.col("ex_date_ms") + CST_OFFSET_MS) // 86_400_000).cast(pl.Date).alias("ex_date"),
            pl.col("dividend_per_share"),
            pl.col("per_share_bonus"),
            pl.col("allotment_ratio"),
            pl.col("allotment_price"),
        ])
        .collect()
    )


def build(prices: pl.DataFrame, events: pl.DataFrame) -> tuple[pl.DataFrame, dict]:
    raw = prices.rename({"close": "raw_close"})
    base = prices.select(["date", "asset", "close"])
    factors, stats = build_factors(base, events, method="bqfq")
    adj = apply_adjust(prices, factors)

    # 派生前收与收益率（后复权序列，跨分区连续）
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
    adj = adj.join(raw.select(["date", "asset", "raw_close"]), on=["date", "asset"], how="left")
    adj = adj.select(OUT_COLS)

    meta = {
        "rows": adj.height,
        "assets": adj["asset"].n_unique(),
        "days": adj["date"].n_unique(),
        "date_min": str(adj["date"].min()),
        "date_max": str(adj["date"].max()),
        "events_in": stats.events_in,
        "events_used": stats.events_used,
        "events_skipped": stats.events_skipped,
        "method": "bqfq",
    }
    return adj, meta


def write_partitions(df: pl.DataFrame, out: Path, force: bool = False) -> int:
    out.mkdir(parents=True, exist_ok=True)
    written = 0
    parts = df.partition_by("date", as_dict=True)
    for (d,), sub in parts.items():
        day = d.isoformat() if isinstance(d, dt.date) else str(d)
        target = out / f"date={day}"
        pq = target / "data.parquet"
        if pq.exists() and not force:
            continue
        target.mkdir(parents=True, exist_ok=True)
        tmp = target / "data.parquet.part"
        sub.write_parquet(tmp)
        tmp.replace(pq)
        (target / "_SUCCESS").touch()
        written += 1
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="构建全市场日线基底")
    ap.add_argument("--dump", type=Path, default=DEFAULT_DUMP_DIR)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--force", action="store_true", help="覆盖已存在的分区")
    ap.add_argument("--dry-run", action="store_true", help="只统计不写盘")
    args = ap.parse_args(argv)

    prices = load_prices(args.dump)
    events = load_events(args.dump)
    print(f"[in] dump {prices.height:,} 行 / {prices['asset'].n_unique():,} 标的 "
          f"/ {prices['date'].n_unique():,} 天")
    print(f"[in] events {events.height:,} 条")

    adj, meta = build(prices, events)
    print(f"[calc] {meta['rows']:,} 行 / {meta['assets']:,} 标的 / {meta['days']:,} 天 "
          f"| {meta['date_min']} ~ {meta['date_max']}")
    print(f"[calc] 事件 使用 {meta['events_used']:,} / 跳过 {meta['events_skipped']:,}"
          f"（跳过=窗口起点前或比率异常）")

    # 自检：收益率不得出现跨除权日的假暴跌
    ret = adj["returns"].drop_nulls()
    bad = ret.filter((ret < -0.7) | (ret > 5.0)).len()
    print(f"[check] 极端收益率(|r|>70% 或 >500%) 行数: {bad}  （后复权后应极少）")

    if args.dry_run:
        print("[dry-run] 不写盘")
        return 0

    n = write_partitions(adj, args.out, force=args.force)
    print(f"[out] 写入 {n} 个分区 -> {args.out}")

    manifest = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"),
                "dump": str(args.dump), "out": str(args.out),
                "partitions_written": n, **meta}
    (args.out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[out] manifest -> {args.out / 'manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

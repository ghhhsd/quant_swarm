"""
全市场融合表 fused_all（v6.24）：以同花顺 dump 的 market_daily 为基底。

为什么需要：
    fused / fused_100_exp 仍分别只有 30 / 100 只，回测截面宽度没扩。
    market_daily 有 5,583 只 × 2,428 天，但只有价量 10 列。
    本脚本把两者合成 fused_all：价量取全市场，深度字段稀疏左连接，
    不编造、不 ffill（守住 PIT 生死线）。

口径：
    - 价量全部来自 market_daily（后复权 bqfq，自研复权，极端收益率 0 行）；
      不用 fused 的 close——fused 有 4 只标的在 2026-11-30 基准断裂。
    - 深度字段只从 fused 取 30 只已有覆盖，其余标的留 NaN。
      这是"已知覆盖"而不是"全市场估值已补齐"，不可对外宣称估值完整。
    - 按年分块处理，避免 1,000 万行 × 21 列一次性载入撑爆内存。

用法：
    python scripts/build_fused_all.py            # 首次全量落盘
    python scripts/build_fused_all.py --dry-run  # 只统计不落盘
"""
import argparse
import json
import sys
from pathlib import Path

import polars as pl

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from quant_swarm.core.data import DataLayout  # noqa: E402
from quant_swarm.core.data.parquet_source import ParquetDataSource  # noqa: E402

OUT_ID = "fused_all"
BASE_GLOB = "date=*/*.parquet"

# 仅取 fused 的深度字段；价量全部以 market_daily 为准
DEEP_COLS = [
    "turnover", "pe_ratio", "pb_ratio", "ps_ratio", "market_cap",
    "announce_date", "report_date", "roe", "gross_margin",
    "yoy_revenue_growth", "main_net_inflow",
]
KEYS = ["date", "asset"]


def load_deep(layout: DataLayout) -> pl.DataFrame:
    p = layout.source_parquet_dir("fused")
    lf = pl.scan_parquet(str(p / BASE_GLOB))
    schema = lf.collect_schema()
    cols = [c for c in DEEP_COLS if c in schema]
    return lf.select([*KEYS, *cols]).collect()


def year_chunks(lf: pl.LazyFrame) -> list[int]:
    years = lf.select(pl.col("date").dt.year().alias("y")).unique().collect()
    return sorted(years["y"].to_list())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--base", default="market_daily",
                    help="价量基底 source_id，可选 market_daily_full")
    ap.add_argument("--out", default=OUT_ID, help="输出 source_id")
    args = ap.parse_args()

    layout = DataLayout().ensure_dirs()
    base_lf = pl.scan_parquet(str(layout.source_parquet_dir(args.base) / BASE_GLOB))
    deep = load_deep(layout)

    print(f"[base] market_daily schema={base_lf.collect_schema()}")
    print(f"[deep] fused 深度字段 {deep.height} 行 / {len(deep.columns)} 列")

    years = year_chunks(base_lf)
    print(f"[plan] {len(years)} 个年度分块: {years[0]}~{years[-1]}")

    if args.dry_run:
        return 0

    out_dir = layout.source_parquet_dir(args.out)
    source = ParquetDataSource(str(out_dir))
    total_rows = 0
    total_assets: set[str] = set()

    for i, year in enumerate(years):
        chunk = base_lf.filter(pl.col("date").dt.year() == year).collect()
        joined = chunk.join(deep, on=KEYS, how="left")
        total_rows += joined.height
        total_assets.update(joined["asset"].to_list())
        if i == 0:
            source.write_partitioned(joined, batch_id=f"{args.out}_full")
        else:
            source.append_partitioned(joined, batch_id=f"{args.out}_full")
        print(f"[{i+1}/{len(years)}] {year}: {joined.height} 行 -> {args.out}")

    manifest = {
        "source_id": args.out,
        "base": args.base,
        "deep_from": "fused",
        "deep_columns": [c for c in DEEP_COLS if c in deep.columns],
        "rows": total_rows,
        "assets": len(total_assets),
        "years": [years[0], years[-1]],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] {total_rows} 行 / {len(total_assets)} 只 -> {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

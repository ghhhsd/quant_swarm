#!/usr/bin/env python
"""合并 AKShare 百度估值（2010–2017）到 FTShare 全市场估值表，输出统一估值源。

背景：
  - FTShare 全市场估值（ftshare_valuation_all）仅 2018 起（9.7M 行）。
  - AKShare 百度股市通估值（akshare_valuation）历史到 1991 起，与 fused 对拍
    零偏差（PE_TTM 中位差 ≤0.003、市值比值 1.0000），可补 2010–2017 整段。
  - PB 不用 AKShare（除权日未复权净资产导致短暂错位），FTShare 2018+ 的 PB 保留，
    2010–2017 的 PB 留空（下游如需可自算）。

口径对齐（§9.16）：
  - pe_ttm -> pe_ratio（与 fused pe_ratio 同名同口径）
  - market_cap 已 ×1e8，单位元，与 fused/FTShare 一致

输出：D:/quant_data/parquet/valuation_full/date=YYYY-MM-DD/*.parquet
  date, asset, pe_ratio, pb_ratio, ps_ratio, market_cap
"""
from __future__ import annotations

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
from quant_swarm.core.event_log import SqliteEventLog  # noqa: E402

FTS = "D:/quant_data/raw/ftshare_all_valuation"
AK = "D:/quant_data/raw/akshare_valuation"
OUT_ID = "valuation_full"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    # 1) FTShare 2018+ 主表
    ft = pl.scan_parquet(f"{FTS}/*.parquet").collect()
    print(f"[fts] {ft.height} rows / {ft['asset'].n_unique()} assets / "
          f"{ft['date'].min()}..{ft['date'].max()}")

    # 2) AKShare 全历史估值（pe_ttm + market_cap）
    ak = pl.concat([pl.read_parquet(f) for f in Path(AK).glob("asset=*.parquet")])
    ak = ak.select(["date", "asset", "pe_ttm", "market_cap"]).rename(
        {"pe_ttm": "pe_ratio_ak", "market_cap": "market_cap_ak"})
    print(f"[ak ] {ak.height} rows / {ak['asset'].n_unique()} assets / "
          f"{ak['date'].min()}..{ak['date'].max()}")

    # 3) 合并：FTShare 为主，AKShare 左连补 pe_ratio/market_cap
    merged = ft.join(ak, on=["date", "asset"], how="left")
    merged = merged.with_columns([
        pl.coalesce(pl.col("pe_ratio"), pl.col("pe_ratio_ak")).alias("pe_ratio"),
        pl.coalesce(pl.col("market_cap"), pl.col("market_cap_ak")).alias("market_cap"),
    ]).drop(["pe_ratio_ak", "market_cap_ak"])

    # 4) 2010–2017 段：FTShare 没有，AKShare 有，需反向补（anti join 后 concat）
    ft_keys = ft.select(["date", "asset"])
    ak_only = ak.join(ft_keys, on=["date", "asset"], how="anti").rename(
        {"pe_ratio_ak": "pe_ratio", "market_cap_ak": "market_cap"})
    # 补上 FTShare 表没有的 pb/ps 列（AKShare 不提供）
    ak_only = ak_only.with_columns([
        pl.lit(None).cast(pl.Float64).alias("pb_ratio"),
        pl.lit(None).cast(pl.Float64).alias("ps_ratio"),
    ])
    # 列顺序对齐 merged
    ak_only = ak_only.select(merged.columns)
    final = pl.concat([merged, ak_only], how="vertical_relaxed")

    # 5) 去重（同 date+asset 可能因 FTShare 重叠出现多行）
    final = final.unique(subset=["date", "asset"], keep="first")
    final = final.sort(["date", "asset"])

    print(f"[out] {final.height} rows / {final['asset'].n_unique()} assets / "
          f"{final['date'].min()}..{final['date'].max()}")
    # 覆盖率
    for c in ["pe_ratio", "market_cap", "pb_ratio"]:
        print(f"       {c}: {final[c].is_not_null().mean():.1%}")

    if args.dry_run:
        return 0

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "valuation_full_events.db"))
    out_dir = layout.source_parquet_dir(OUT_ID)
    source = ParquetDataSource(str(out_dir), event_log=event_log)
    for y, grp in final.group_by(pl.col("date").dt.year(), maintain_order=True):
        source.write_partitioned(grp, batch_id=f"{OUT_ID}_{y[0]}")
    manifest = {
        "source_id": OUT_ID,
        "rows": final.height,
        "assets": final["asset"].n_unique(),
        "date_range": [str(final["date"].min()), str(final["date"].max())],
        "pe/market_cap": "FTShare(2018+) + AKShare百度(1991起)，零偏差对拍",
        "pb_ratio": "仅 FTShare 2018+；2010-2017 留空(AKShare除权日口径缺陷)",
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] -> {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

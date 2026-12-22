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

from qdata import DataLayout  # noqa: E402
from qdata.parquet_source import ParquetDataSource  # noqa: E402
from qledger.event_log import SqliteEventLog  # noqa: E402

FTS = "D:/quant_data/raw/ftshare_all_valuation"
AK = "D:/quant_data/raw/akshare_valuation"
OUT_ID = "valuation_full"


def load_ak_valuation(ak_dir: Path) -> pl.DataFrame:
    """读取 AKShare 分片；资产代码来自文件名 asset=<code>.parquet。

    分片内部只有 date/pe_ttm/market_cap 三列，date 是字符串；FTShare 主表
    的 date 是 Date 类型，join 前必须统一，否则键无法匹配（实测 2026-12-16
    dry-run 曾因假设分片含 asset 列而 ColumnNotFoundError）。
    """
    parts = []
    for f in sorted(Path(ak_dir).glob("asset=*.parquet")):
        asset = f.stem.split("=", 1)[1]
        df = pl.read_parquet(f)
        if "asset" in df.columns:
            raise ValueError(f"{f.name}: 分片不应含 asset 列（文件名即资产）")
        parts.append(df.with_columns(pl.lit(asset).alias("asset")))
    if not parts:
        raise ValueError(f"{ak_dir}: 无 asset=*.parquet 分片")
    ak = pl.concat(parts, how="vertical_relaxed")
    return ak.select([
        pl.col("date").str.to_date(strict=False).alias("date"),
        pl.col("asset"),
        pl.col("pe_ttm").alias("pe_ratio_ak"),
        pl.col("market_cap").alias("market_cap_ak"),
    ])


def _existing_dates(out_dir: Path) -> set:
    import datetime as dt
    out = set()
    for p in out_dir.glob("date=*"):
        try:
            out.add(dt.date.fromisoformat(p.name.split("=", 1)[1]))
        except ValueError:
            continue
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--incremental", action="store_true",
                    help="只追加 valuation_full 尚不存在的日期分区（路线 B 日更）")
    args = ap.parse_args()

    # 1) FTShare 2018+ 主表
    ft = pl.scan_parquet(f"{FTS}/*.parquet").collect()
    print(f"[fts] {ft.height} rows / {ft['asset'].n_unique()} assets / "
          f"{ft['date'].min()}..{ft['date'].max()}")

    # 2) AKShare 全历史估值（pe_ttm + market_cap）
    ak = load_ak_valuation(Path(AK))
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
    existing = _existing_dates(out_dir)
    if args.incremental and existing:
        final = final.filter(~pl.col("date").is_in(sorted(existing)))
        print(f"[inc] 跳过 {len(existing)} 个既有分区，待追加 {final.height} 行")
        if final.is_empty():
            return 0
    # append_partitioned：已存在分区跳过、旧分区不动，保证幂等与分区不可变
    for y, grp in final.group_by(pl.col("date").dt.year(), maintain_order=True):
        source.append_partitioned(grp, batch_id=f"{OUT_ID}_{y[0]}")
    all_dates = sorted(existing | set(final["date"].to_list()))
    import pyarrow.parquet as pq
    total_rows = sum(
        pq.ParquetFile(f).metadata.num_rows
        for f in sorted(out_dir.glob("date=*/*.parquet"))
    )
    old_manifest = {}
    mpath = out_dir / "manifest.json"
    if args.incremental and mpath.exists():
        try:
            old_manifest = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old_manifest = {}
    manifest = {
        "source_id": OUT_ID,
        "rows": total_rows,
        "append_rows": final.height if args.incremental else None,
        "assets": (old_manifest.get("assets", final["asset"].n_unique())
                   if args.incremental else final["asset"].n_unique()),
        "date_range": [str(all_dates[0]), str(all_dates[-1])],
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

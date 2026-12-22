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

路线 B（2026-12-22 用户拍板）：
    - --incremental：只处理 market_daily 中 fused_all 尚不存在的日期分区，
      走 append_partitioned 追加，旧分区不动；写入前做全市场宽度/空值断言。
    - financials_full 由「披露日精确 join」改为 PIT as-of 合并
      （announce_date <= trade_date 取最近一期，绝不前视、不手工 ffill），
      修复 Q118 未覆盖的 roe/gross_margin/yoy_revenue_growth 全空缺口。

用法：
    python scripts/build_fused_all.py            # 首次全量落盘
    python scripts/build_fused_all.py --incremental --deep-source ftshare_all
    python scripts/build_fused_all.py --dry-run  # 只统计不落盘
"""
import argparse
import datetime as dt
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

OUT_ID = "fused_all"
BASE_GLOB = "date=*/*.parquet"

# 仅取 fused 的深度字段；价量全部以 market_daily 为准
DEEP_COLS = [
    "turnover", "pe_ratio", "pb_ratio", "ps_ratio", "market_cap",
    "announce_date", "report_date", "roe", "gross_margin",
    "yoy_revenue_growth", "main_net_inflow",
]
KEYS = ["date", "asset"]


# FTShare 全市场深度源（v6.25）：估值 2018 起、资金流 2024 起
FTS_VAL_COLS = ["market_cap", "pe_ratio", "pb_ratio", "ps_ratio"]
FTS_FLOW_COLS = ["main_net_inflow"]
FIN_COLS = ["roe", "gross_margin", "yoy_revenue_growth"]


def resolve_valuation_dir(layout: DataLayout) -> Path:
    """统一估值源优先；未生成时回退旧 FTShare 表（v6.25 行为）。"""
    unified = layout.source_parquet_dir("valuation_full")
    if unified.exists():
        return unified
    return layout.source_parquet_dir("ftshare_valuation_all")


def load_deep(layout: DataLayout, deep_source: str = "fused") -> pl.DataFrame:
    """加载深度字段。

    deep_source="fused"：仅原 30 只，保持旧行为。
    deep_source="ftshare_all"：以统一估值源 valuation_full 为主表
        （5,583 只 / 11.3M 行，FTShare 2018+ + AKShare 补 1991-2017），
        未生成时回退旧 FTShare 表；左连接资金流与 fused 独有列。

    【关键修复 v6.25】初版以 fused（30 只 / 68K 行）作 join 主表，
    把 FTShare 全市场当"新列"左连，结果只保留 30 只的行——9.7M 行
    估值全被丢弃，fused_deep 里 market_cap 仅覆盖 0.4%。必须反过来：
    主表 = 覆盖最广的全市场估值，其余源都是被 join 的补充列。
    """
    fused_lf = pl.scan_parquet(str(layout.source_parquet_dir("fused") / BASE_GLOB))
    schema = fused_lf.collect_schema()

    if deep_source == "fused":
        cols = [c for c in DEEP_COLS if c in schema]
        return fused_lf.select([*KEYS, *cols]).collect()

    # 1) 主表：统一估值源优先（FTShare 2018+ + AKShare 补 1991-2017），
    #    未生成时回退旧 FTShare 表，保持 v6.25 行为。
    val_lf = pl.scan_parquet(str(resolve_valuation_dir(layout) / BASE_GLOB))
    val_cols = [c for c in FTS_VAL_COLS if c in val_lf.collect_schema()]
    deep = val_lf.select([*KEYS, *val_cols]).collect()

    # 2) 左连接资金流（2024 起）
    flow_lf = pl.scan_parquet(
        str(layout.source_parquet_dir("ftshare_capital_flow_all") / BASE_GLOB))
    flow_cols = [c for c in FTS_FLOW_COLS if c in flow_lf.collect_schema()]
    if flow_cols:
        deep = deep.join(
            flow_lf.select([*KEYS, *flow_cols]).collect(), on=KEYS, how="left")

    # 3) 财务三字段（roe/毛利率/营收增速）：优先全市场 PIT 表 financials_full
    #    （同花顺披露当时数值 + efinance 真实披露日），缺失时回落 fused 的 30 只。
    fin_dir = layout.source_parquet_dir("financials_full")
    fin_p = fin_dir / BASE_GLOB
    fin_cols = []
    # 不能用 glob 路径的 parent.exists()：parent 是字面 "date=*" 目录，恒为 False
    if fin_dir.exists():
        fin_lf = pl.scan_parquet(str(fin_p))
        fin_cols = [c for c in FIN_COLS if c in fin_lf.collect_schema()]
        if fin_cols:
            fin = fin_lf.select([*KEYS, *fin_cols]).collect()
            fin = fin.rename({c: f"{c}_new" for c in fin_cols})
            deep = deep.join(fin, on=KEYS, how="left")
            deep = deep.with_columns([
                pl.coalesce(pl.col(f"{c}_new"),
                            pl.col(c) if c in deep.columns else pl.lit(None))
                .alias(c) if c in deep.columns
                else pl.col(f"{c}_new").alias(c)
                for c in fin_cols
            ]).drop([f"{c}_new" for c in fin_cols])

    # 4) fused 三财务字段兜底：新源（financials_full）优先，旧 30 只仅补空
    fallback_cols = [c for c in fin_cols if c in schema]
    if fallback_cols:
        fb = fused_lf.select([*KEYS, *fallback_cols]).collect()
        fb = fb.rename({c: f"{c}_fb" for c in fallback_cols})
        deep = deep.join(fb, on=KEYS, how="left")
        deep = deep.with_columns([
            pl.coalesce(pl.col(c), pl.col(f"{c}_fb")).alias(c)
            if c in deep.columns else pl.col(f"{c}_fb").alias(c)
            for c in fallback_cols
        ]).drop([f"{c}_fb" for c in fallback_cols])

    # 5) fused 独有列（换手率等，全市场新源没有的字段）——左连接补到主表
    consumed = FTS_VAL_COLS + FTS_FLOW_COLS + fin_cols
    fused_only = [c for c in DEEP_COLS
                  if c in schema and c not in consumed]
    if fused_only:
        deep = deep.join(
            fused_lf.select([*KEYS, *fused_only]).collect(), on=KEYS, how="left")

    # 4) 2010-2017 的旧估值兜底：fused 中不在主表键集合里的行（仅原 30 只），
    #    保证回溯窗口不因估值源 2018 起点而截断
    fused_all_cols = [c for c in DEEP_COLS if c in schema]
    tail = (fused_lf.select([*KEYS, *fused_all_cols]).collect()
            .join(deep.select(KEYS), on=KEYS, how="anti"))
    if tail.height:
        # 列顺序必须与 deep 一致，否则 polars concat 报 schema names differ
        tail = tail.select([c for c in deep.columns])
        deep = pl.concat([deep, tail], how="vertical_relaxed")

    return deep


def load_financials_pit(layout: DataLayout) -> pl.DataFrame:
    """读 financials_full 事件表，按真实披露交易日排序用于 as-of 合并。"""
    fin_dir = layout.source_parquet_dir("financials_full")
    path = fin_dir / BASE_GLOB
    if not fin_dir.exists():
        return pl.DataFrame()
    cols = ["date", "asset", "report_date", "announce_date", *FIN_COLS]
    fin = pl.scan_parquet(str(path))
    schema = fin.collect_schema()
    cols = [c for c in cols if c in schema]
    if not all(c in cols for c in ("date", "asset")):
        return pl.DataFrame()
    return fin.select(cols).collect().sort("date")


def apply_financials_pit(chunk: pl.DataFrame, fin: pl.DataFrame) -> pl.DataFrame:
    """PIT as-of 合并财务三字段：只取 announce_date <= trade_date 的最近一期。

    不 ffill 单条事件、不编造未来值；report_date/announce_date 随值一起落盘，
    保证下游因子可审计。 financials_full 的 date 已对齐到「不早于真实披露日」
    的首个交易日（build_financials_full.py:6），故 join_asof(strategy="backward")
    严格满足无前视。
    """
    if fin.is_empty():
        return chunk
    need = ["date", "asset", "report_date", "announce_date", *FIN_COLS]
    have = [c for c in need if c in fin.columns]
    right = (
        fin.filter(pl.col("date") <= chunk["date"].max())
        .select(have).rename({"date": "_fin_date"})
        .sort("_fin_date")
    )
    grid = chunk.select(["date", "asset"]).unique().sort(["date", "asset"])
    pit = grid.join_asof(
        right, left_on="date", right_on="_fin_date",
        by="asset", strategy="backward",
    ).select(["date", "asset"] + [c for c in have if c not in ("date", "asset")])
    out = chunk.join(pit, on=KEYS, how="left", suffix="_pit")
    updates = []
    drop_cols = []
    for c in have:
        if c in ("date", "asset"):
            continue
        if c in chunk.columns:
            # 右表同名列被 join 加 _pit 后缀，PIT as-of 优先，旧精确值兜底
            updates.append(pl.coalesce(pl.col(f"{c}_pit"), pl.col(c)).alias(c))
            drop_cols.append(f"{c}_pit")
        # 否则右表列已原名进入 out，无需额外更新
    return out.with_columns(updates).drop(drop_cols)


def existing_partition_dates(out_dir: Path) -> set[dt.date]:
    dates: set[dt.date] = set()
    for p in out_dir.glob("date=*"):
        try:
            dates.add(dt.date.fromisoformat(p.name.split("=", 1)[1]))
        except ValueError:
            continue
    return dates


def assert_new_partition_quality(joined: pl.DataFrame, out_dir: Path,
                                 min_rows: int) -> list[dt.date]:
    """新分区写入前检查宽度与关键列无空值；残缺则拒写。"""
    existing = existing_partition_dates(out_dir)
    new_dates = sorted({d for d in joined["date"].to_list() if d not in existing})
    if not new_dates:
        return []
    for d in new_dates:
        part = joined.filter(pl.col("date") == d)
        if part.height < min_rows:
            raise ValueError(
                f"新分区 {d} 仅 {part.height} 行 < 全市场下限 {min_rows}，拒写残缺分区")
        for col in ("date", "asset", "close", "volume"):
            if col in part.columns and part[col].is_null().any():
                raise ValueError(f"新分区 {d} 关键列 {col} 含空值，拒写残缺分区")
    return new_dates


def year_chunks(lf: pl.LazyFrame) -> list[int]:
    years = lf.select(pl.col("date").dt.year().alias("y")).unique().collect()
    return sorted(years["y"].to_list())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--base", default="market_daily",
                    help="价量基底 source_id，可选 market_daily_full")
    ap.add_argument("--out", default=OUT_ID, help="输出 source_id")
    ap.add_argument("--deep-source", choices=["fused", "ftshare_all"],
                    default="fused", help="深度字段来源，v6.25 新增 ftshare_all")
    ap.add_argument("--incremental", action="store_true",
                    help="只追加输出表尚不存在的日期分区（路线 B 日更）")
    ap.add_argument("--pit-financials", action="store_true", default=True,
                    help="financials_full 按 PIT as-of 合并（默认开启）")
    ap.add_argument("--no-pit-financials", dest="pit_financials",
                    action="store_false", help="关闭 PIT 财务合并（旧精确 join 行为）")
    ap.add_argument("--min-rows", type=int, default=5000,
                    help="新分区全市场行数下限，低于该值拒写残缺分区")
    args = ap.parse_args()

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "fused_all_events.db"))
    base_lf = pl.scan_parquet(str(layout.source_parquet_dir(args.base) / BASE_GLOB))
    out_dir = layout.source_parquet_dir(args.out)
    existing = existing_partition_dates(out_dir)
    batch_id = f"{args.out}_{'incremental' if args.incremental else 'full'}"
    if args.incremental and existing:
        base_lf = base_lf.filter(~pl.col("date").is_in(sorted(existing)))
    deep = load_deep(layout, args.deep_source)
    fin = load_financials_pit(layout) if args.pit_financials else pl.DataFrame()

    print(f"[base] market_daily schema={base_lf.collect_schema()}")
    print(f"[deep] {args.deep_source} 深度字段 {deep.height} 行 / "
          f"{len(deep.columns)} 列，PIT财务合并={args.pit_financials} ({fin.height} 事件行)")
    for col in ("market_cap", "pe_ratio", "pb_ratio", "main_net_inflow"):
        if col in deep.columns:
            print(f"       {col} 覆盖 {deep[col].is_not_null().mean():.1%}")

    years = year_chunks(base_lf)
    if not years:
        print(f"[noop] 无待追加新日期分区（既有 {len(existing)} 个分区）")
        return 0
    print(f"[plan] {len(years)} 个年度分块: {years[0]}~{years[-1]}，"
          f"写入模式={batch_id}")

    if args.dry_run:
        return 0

    source = ParquetDataSource(str(out_dir), event_log=event_log)
    total_rows = 0
    total_assets: set[str] = set()

    for i, year in enumerate(years):
        chunk = base_lf.filter(pl.col("date").dt.year() == year).collect()
        joined = chunk.join(deep, on=KEYS, how="left")
        if args.pit_financials:
            joined = apply_financials_pit(joined, fin)
        new_dates = assert_new_partition_quality(joined, out_dir, args.min_rows)
        if not new_dates:
            continue
        to_write = joined.filter(pl.col("date").is_in(new_dates))
        source.append_partitioned(to_write, batch_id=batch_id)
        total_rows += to_write.height
        total_assets.update(to_write["asset"].to_list())
        print(f"[{i+1}/{len(years)}] {year}: {to_write.height} 行 / "
              f"{len(new_dates)} 个新分区 -> {args.out}")

    import pyarrow.parquet as pq
    all_files = sorted(out_dir.glob("date=*/*.parquet"))
    total_all = sum(pq.ParquetFile(f).metadata.num_rows for f in all_files)
    old_manifest = {}
    mpath = out_dir / "manifest.json"
    if args.incremental and mpath.exists():
        try:
            old_manifest = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old_manifest = {}
    manifest = {
        "source_id": args.out,
        "base": args.base,
        "deep_from": args.deep_source,
        "valuation_source": (
            resolve_valuation_dir(layout).name
            if args.deep_source == "ftshare_all" else None
        ),
        "pit_financials": args.pit_financials,
        "incremental": args.incremental,
        "deep_columns": [c for c in DEEP_COLS if c in deep.columns],
        "rows": total_all,
        "append_rows": total_rows,
        "append_assets": len(total_assets),
        "assets": (old_manifest.get("assets", len(total_assets))
                   if args.incremental else len(total_assets)),
        "years": [years[0], years[-1]],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] 追加 {total_rows} 行 / {len(total_assets)} 只，"
          f"表内合计 {total_all} 行 -> {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

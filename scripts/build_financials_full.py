#!/usr/bin/env python
"""合并同花顺财务数值 + 巨潮财报公告披露日 -> L1 financials_full。

PIT 设计（与现有 fused 财务字段一致）：
  date = 真实披露日（巨潮 announcementTime），仅披露日当日有值，不 ffill。
  披露日若非交易日，向后对齐到最近交易日（保证不早于真实披露日，无前视）。
  下游因子层按需 ffill，本表守住"披露前不可见"的生死线。

口径：
  数值 = 同花顺 indicators（披露当时值，已对拍 14/14）
  披露日 = 巨潮财报公告 announcementTime（官方源，与 fused 对拍 16/16）

输出：parquet/financials_full/date=YYYY-MM-DD/*.parquet
  date, asset, report_date, announce_date, roe, gross_margin, yoy_revenue_growth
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

THS = Path("D:/quant_data/raw/ths_financials/data.parquet")
# 披露日来源优先级：efinance（2016+ 全市场真实公告日）> 巨潮（已封禁，仅 20 只半成品）
ANN_EFINANCE = Path("D:/quant_data/raw/efinance_report_dates/data.parquet")
ANN_CNINFO = Path("D:/quant_data/raw/ann_dates_cninfo/data.parquet")
OUT_ID = "financials_full"
FIN_COLS = ["roe", "gross_margin", "yoy_revenue_growth"]

# 法定披露截止日 + 安全缓冲（保守，无前视）
# 实测 467 行真值：纯法定日期有 20 行（4.3%，多为科创板）真实披露晚于截止日，
# 会提前生效造成前视。加 2 个月缓冲后 467/467 全部安全（含极端延迟样本）。
# 仅当真实披露日（巨潮）不可用时兜底
STATUTORY = {"03-31": "06-30", "06-30": "10-31",
             "09-30": "12-31", "12-31": "06-30"}


def statutory_date(report_date: str) -> str:
    """报告期末 -> 法定截止日+2月缓冲（年报用次年 6/30）。"""
    md = report_date[5:]
    y = int(report_date[:4])
    if md == "12-31":
        return f"{y + 1}-06-30"
    return f"{y}-{STATUTORY[md]}"


def trading_calendar() -> list[str]:
    """从价量主表取交易日序列（比同花顺日历更贴近回测基底）。"""
    lf = pl.scan_parquet("D:/quant_data/parquet/market_daily_full/date=*/*.parquet")
    return sorted(str(d) for d in
                  lf.select(pl.col("date").unique()).collect()["date"].to_list())


def align_to_trading_day(df: pl.DataFrame, cal: list[str]) -> pl.DataFrame:
    """披露日向后对齐到最近交易日（含当日）。用 searchsorted 思路向量化。"""
    import bisect
    shifts = sorted({d for d in df["announce_date"].to_list() if d not in set(cal)})
    if not shifts:
        return df
    mapped = {}
    for d in shifts:
        i = bisect.bisect_left(cal, d)
        mapped[d] = cal[i] if i < len(cal) else None
    print(f"[align] {len(shifts)} 非交易日披露日映射到最近交易日")
    df = df.with_columns(
        pl.col("announce_date")
        .replace_strict(mapped, default=pl.col("announce_date"), return_dtype=pl.Utf8)
        .alias("date_raw")
    )
    return df.with_columns(pl.col("date_raw").str.to_date().alias("date"))


def build() -> pl.DataFrame:
    if not THS.exists():
        raise FileNotFoundError(THS)

    ths = pl.scan_parquet(str(THS)).with_columns(
        pl.col("report_date").cast(pl.Utf8)
    ).collect()
    print(f"[ths] {ths.height} rows / {ths['asset'].n_unique()} assets / "
          f"{ths['report_date'].n_unique()} periods")

    # 披露日：优先 efinance 真实公告日（2016+ 全市场），其次巨潮残量，
    # 均缺失时用法定截止日保守兜底
    ann = None
    if ANN_EFINANCE.exists():
        ann = pl.scan_parquet(str(ANN_EFINANCE)).select([
            "asset", "report_date", "announce_date"
        ]).with_columns([
            pl.col("report_date").cast(pl.Utf8),
            pl.col("announce_date").cast(pl.Utf8),
        ]).collect()
        print(f"[ann:efinance] {ann.height} rows / {ann['asset'].n_unique()} assets")
    elif ANN_CNINFO.exists():
        ann = pl.scan_parquet(str(ANN_CNINFO)).select([
            "asset", "report_date", "announce_date"
        ]).with_columns([
            pl.col("report_date").cast(pl.Utf8),
            pl.col("announce_date").cast(pl.Utf8),
        ]).collect()
        print(f"[ann:cninfo] {ann.height} rows / {ann['asset'].n_unique()} assets")

    if ann is not None:
        df = ths.join(ann, on=["asset", "report_date"], how="left")
        print(f"[ann] matched={df['announce_date'].is_not_null().sum()}/{df.height}")
    else:
        print("[ann] 无真实披露日来源，全部用法定截止日兜底（保守无前视）")
        df = ths.with_columns(pl.lit(None).cast(pl.Utf8).alias("announce_date"))

    real_n = df["announce_date"].is_not_null().sum()
    # 先标记来源（此时 announce_date 仍保留原始 null），再填充
    src_label = "efinance" if (ANN_EFINANCE.exists()) else (
        "cninfo" if ANN_CNINFO.exists() else "statutory")
    df = df.with_columns(
        pl.when(pl.col("announce_date").is_null())
        .then(pl.lit("statutory"))
        .otherwise(pl.lit(src_label))
        .alias("ann_source")
    ).with_columns(
        pl.when(pl.col("announce_date").is_null())
        .then(pl.col("report_date").map_elements(
            statutory_date, return_dtype=pl.Utf8))
        .otherwise(pl.col("announce_date"))
        .alias("announce_date")
    )
    print(f"[pit] 真实披露日 {real_n} 行 / 法定兜底 {df.height - real_n} 行")
    # 披露日合理性：法定上限约报告期后 4 个月（年报次年 4/30 = 120 天），
    # 极少数延迟披露可到 400 天；超过视为标题解析错误，剔除
    df = df.with_columns([
        pl.col("report_date").str.to_date().alias("_rd"),
        pl.col("announce_date").str.to_date().alias("_ad"),
    ])
    before = df.height
    df = df.filter((pl.col("_ad") >= pl.col("_rd")) &
                   ((pl.col("_ad") - pl.col("_rd")).dt.total_days() <= 400))
    print(f"[sanity] 剔除披露日异常 {before - df.height} 行")
    df = df.drop(["_rd", "_ad"])

    # 披露日向后对齐到交易日
    cal = trading_calendar()
    df = align_to_trading_day(df, cal)
    df = df.filter(pl.col("date").is_not_null())

    df = df.select(["date", "asset", "report_date", "announce_date",
                    "ann_source", *FIN_COLS])
    print(f"[out] {df.height} rows / {df['asset'].n_unique()} assets / "
          f"dates {df['date'].min()} .. {df['date'].max()}")
    for c in FIN_COLS:
        n = df[c].is_not_null().sum()
        print(f"       {c}: {n} ({n / df.height:.1%})")
    return df


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    df = build()
    if args.dry_run:
        return 0

    layout = DataLayout().ensure_dirs()
    out_dir = layout.source_parquet_dir(OUT_ID)
    event_log = SqliteEventLog(str(layout.events_dir / "financials_full_events.db"))
    source = ParquetDataSource(str(out_dir), event_log=event_log)
    for y, grp in df.group_by(pl.col("date").dt.year(), maintain_order=True):
        source.write_partitioned(grp, batch_id=f"{OUT_ID}_{y[0]}")
        print(f"  wrote year {y[0]}: {grp.height} rows")
    manifest = {
        "source_id": OUT_ID,
        "rows": df.height,
        "assets": df["asset"].n_unique(),
        "date_range": [str(df["date"].min()), str(df["date"].max())],
        "pit": "date=巨潮财报公告真实披露日，非交易日向后对齐，仅当日有值不 ffill",
        "value_source": "同花顺 financials/indicators（披露当时口径）",
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] -> {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""
截面宽度对照：同一因子在全市场 vs 原 30 只上的横截面 Rank IC。

目的：回答"扩池到底有没有用"这类问题时不靠拍脑袋。
本脚本只做最基础的 20 日动量 vs 次日收益，作为**宽度效应**的探针，
不代表项目最终因子集的收益能力。

口径：
- factor = close(t)/close(t-20) - 1（后复权价）
- target = close(t+1)/close(t) - 1
- 每日对截面上所有有效标的分别 rank，再算 Pearson(rank_f, rank_r)
- 全样本按日等权平均，输出 IC 均值 / 标准差 / 有效天数

用法：
    python scripts/eval_breadth_ic.py --base fused_full --nold 30
"""
import argparse
import sys
from pathlib import Path

import polars as pl

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from quant_swarm.core.data import DataLayout  # noqa: E402


def score(df: pl.DataFrame, prefix: str) -> pl.DataFrame:
    return (
        df.with_columns([
            pl.col("f").rank().over("date").alias(f"{prefix}_fr"),
            pl.col("fwd").rank().over("date").alias(f"{prefix}_rr"),
        ])
        .group_by("date")
        .agg(pl.corr(f"{prefix}_fr", f"{prefix}_rr").alias("ic"))
        .drop_nulls()
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="fused_full")
    ap.add_argument("--old", default="fused", help="对照组 source_id")
    ap.add_argument("--window", type=int, default=20)
    args = ap.parse_args()

    layout = DataLayout()
    p = layout.source_parquet_dir(args.base) / "date=*/*.parquet"
    df = (
        pl.scan_parquet(str(p))
        .select(["date", "asset", "close"])
        .with_columns([
            (pl.col("close") / pl.col("close").shift(args.window).over("asset") - 1).alias("f"),
            (pl.col("close").shift(-1).over("asset") / pl.col("close") - 1).alias("fwd"),
        ])
        .filter(pl.col("f").is_not_null() & pl.col("fwd").is_not_null())
        .collect()
    )
    all_ic = score(df, "all")

    old_p = layout.source_parquet_dir(args.old) / "date=*/*.parquet"
    old_assets = pl.scan_parquet(str(old_p)).select("asset").unique().collect()["asset"].to_list()
    old_ic = score(df.filter(pl.col("asset").is_in(old_assets)), "old")

    for name, ic in (("full", all_ic), (f"old({len(old_assets)})", old_ic)):
        print(f"{name:12s} IC mean={ic['ic'].mean(): .5f} "
              f"std={ic['ic'].std():.5f} days={ic.height}")
    print(f"IC 波动下降 = {1 - all_ic['ic'].std() / old_ic['ic'].std():.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

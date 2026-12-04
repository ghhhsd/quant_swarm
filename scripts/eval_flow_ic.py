"""
资金流深度字段的截面 Rank IC 探针（v6.25）。

目的：验证 FTShare 全市场资金流字段是否真实可用、口径一致，
而不是只看"拉了多少行"。这是扩池回测能否用价值/资金流因子的前置证据。

口径：
- factor = main_net_inflow（主力净流入，元）
- target = close(t+1)/close(t) - 1（fused_full 后复权价）
- 每日对截面上所有有效标的分别 rank，再算 Pearson(rank_f, rank_r)
- 按日等权平均，输出 IC 均值 / 标准差 / 有效天数 / 标的数

注意：单因子 IC 接近 0 不构成策略，本脚本只证明字段可用、
无口径断裂；不代表项目最终因子集的收益能力。

用法：
    python scripts/eval_flow_ic.py
"""
import argparse
import sys
from pathlib import Path

import polars as pl

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from quant_swarm.core.data import DataLayout  # noqa: E402


def score(df: pl.DataFrame) -> pl.DataFrame:
    return (
        df.with_columns([
            pl.col("main_net_inflow").rank().over("date").alias("fr"),
            pl.col("fwd").rank().over("date").alias("rr"),
        ])
        .group_by("date")
        .agg(pl.corr("fr", "rr").alias("ic"))
        .drop_nulls()
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--flow", default=None,
                    help="资金流 parquet 通配路径，默认从 raw_dir 推断")
    ap.add_argument("--base", default="fused_full")
    args = ap.parse_args()

    layout = DataLayout()
    flow_p = args.flow or str(layout.raw_dir / "ftshare_all_flow" / "*.parquet")
    px_p = str(layout.source_parquet_dir(args.base) / "date=*/*.parquet")

    flow = pl.scan_parquet(flow_p).select(["date", "asset", "main_net_inflow"]).collect()
    px = pl.scan_parquet(px_p).select(["date", "asset", "close"]).collect()

    df = (
        flow.join(px, on=["date", "asset"], how="inner")
        .with_columns(
            (pl.col("close").shift(-1).over("asset") / pl.col("close") - 1).alias("fwd")
        )
        .filter(pl.col("fwd").is_not_null() & pl.col("main_net_inflow").is_not_null())
    )

    ic = score(df)
    print(f"资金流因子 Rank IC：均值 {ic['ic'].mean():.5f} / "
          f"标准差 {ic['ic'].std():.5f} / 有效天 {ic.height} / "
          f"标的 {df['asset'].n_unique()} / 样本 {df.height}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

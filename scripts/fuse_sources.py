"""
六源融合脚本（v5.13）：把六张 L1 源表融合成一张 fused 表。

背景（用户决策 2026-11-29）：
1. 数据源数据来自外部，是用户负责的部分，不是项目需要负责的部分；
   项目不再对"数据溯源"负责，只认一张融合表这一个数据源。
2. 以后可能切换专业数据源，所以把六源交叉融合成单一数据，删掉其它表，
   之后增量也只往这张 fused 表追加。

融合规则（沿用 MultiSourceAligner 的既有语义）：
- 以价量基准表（tencent_price）为 (date, asset) 网格基准；
- 其余低频表 left join，稀疏字段保持 NaN 不 ffill（守住 PIT 生死线）；
- 基准表整列全 NaN 的字段允许被辅助表真实值覆盖（如 turnover）。

落盘：
- 新 source_id = "fused"，避免与旧表分区冲突；
- 首次全量用 write_partitioned；之后增量走 append_partitioned。

用法：
    python scripts/fuse_sources.py                 # 首次全量融合落盘
    python scripts/fuse_sources.py --incremental   # 增量：只追加新交易日
    python scripts/fuse_sources.py --dry-run       # 只看融合结果不落盘
"""
import argparse
import sys
from typing import Dict

import polars as pl

from quant_swarm.core.data import DataLayout, IngestPipeline
from quant_swarm.core.data.aligner import MultiSourceAligner
from quant_swarm.core.event_log import SqliteEventLog

FUSED_SOURCE_ID = "fused"

# 六源清单（与 orchestration/data_loading.py 的 DEFAULT_MULTI_SOURCE 一致）
BASE_SOURCE_ID = "tencent_price"
AUX_SOURCE_IDS = [
    "baostock_valuation",
    "ftshare_valuation",
    "baostock_fundamental_pit",
    "ftshare_capital_flow",
]


def load_fused_inputs(layout: DataLayout, pipeline: IngestPipeline,
                      start_date=None, end_date=None) -> Dict[str, pl.DataFrame]:
    """读六源 L1 → {source_id: df}。"""
    base = pipeline.load_parquet(BASE_SOURCE_ID, start_date, end_date)
    aux = {
        sid: pipeline.load_parquet(sid, start_date, end_date)
        for sid in AUX_SOURCE_IDS
    }
    return {"base": base, **aux}


def fuse(layout: DataLayout, base: pl.DataFrame,
         aux: Dict[str, pl.DataFrame], event_log) -> pl.DataFrame:
    """六源 → 融合长表。"""
    aligner = MultiSourceAligner(event_log=event_log)
    result = aligner.align(base, aux)
    df = result.df
    print(f"融合完成：{df.height} 行, {df['asset'].n_unique()} 只, "
          f"{df['date'].n_unique()} 天, {len(df.columns)} 字段")
    print(f"  字段：{sorted(df.columns)}")
    return df


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--incremental", action="store_true",
                        help="增量追加：只写 fused 表尚不存在的新交易日分区")
    parser.add_argument("--dry-run", action="store_true",
                        help="只融合不落盘")
    parser.add_argument("--start", type=str, default=None)
    parser.add_argument("--end", type=str, default=None)
    args = parser.parse_args()

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(str(layout.events_dir / "fuse_sources_events.db"))
    pipeline = IngestPipeline(layout, event_log=event_log)

    # 融合时读全量（增量场景下，旧 fused 分区已在，新源数据 join 后按
    # 分区判断哪些日期是新交易日）。
    inputs = load_fused_inputs(layout, pipeline, args.start, args.end)
    base = inputs.pop("base")
    fused_df = fuse(layout, base, inputs, event_log)

    if args.dry_run:
        print("--dry-run：不落盘")
        return 0

    from quant_swarm.core.data.parquet_source import ParquetDataSource
    parquet_dir = layout.source_parquet_dir(FUSED_SOURCE_ID)
    source = ParquetDataSource(str(parquet_dir), event_log=event_log)

    if args.incremental:
        # 追加式：只写不存在的日期分区
        source.append_partitioned(fused_df, batch_id=f"{FUSED_SOURCE_ID}_incr")
        print("增量追加完成（仅新交易日写入，旧分区不动）")
    else:
        # 首次全量
        source.write_partitioned(fused_df, batch_id=f"{FUSED_SOURCE_ID}_full")
        print("全量融合落盘完成")

    return 0


if __name__ == "__main__":
    sys.exit(main())

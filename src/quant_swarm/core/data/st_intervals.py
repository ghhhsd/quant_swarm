"""ST 区间表读取（生产侧）。

优先级：FTShare 结构化历史 > 巨潮公告解析表。两者都是非分区单文件，
列 asset / start_date / end_date / flag，end_date 为 null 表示至今仍 ST。
文件不存在返回 None（不启用 ST 过滤，由产物口径记录实际是否启用）。
"""
from typing import Optional

import polars as pl

from quant_swarm.core.data.layout import DataLayout

ST_INTERVALS_PATH = ("parquet", "st_intervals", "data.parquet")
# FTShare 结构化 ST 历史优先：50 只/批、带明确起止日与公告日，
# 且已验证比巨潮公告解析更完整。独立路径避免巨潮重拉任务覆盖。
ST_FTSHARE_PATH = ("parquet", "st_intervals_ftshare", "data.parquet")


def load_st_intervals(layout: Optional[DataLayout] = None) -> Optional[pl.DataFrame]:
    """从 L1 读取 ST 区间表；文件不存在返回 None。"""
    layout = layout or DataLayout()
    for rel in (ST_FTSHARE_PATH, ST_INTERVALS_PATH):
        path = layout.root.joinpath(*rel)
        if not path.exists():
            continue
        iv = pl.read_parquet(path)
        required = {"asset", "start_date", "end_date"}
        if iv.height == 0 or not required.issubset(iv.columns):
            continue
        return iv.select([c for c in ("asset", "start_date", "end_date", "flag")
                          if c in iv.columns])
    return None

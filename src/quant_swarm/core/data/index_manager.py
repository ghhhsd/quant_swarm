"""
MultiIndex (code + trade_date) 标准化（v3.6 P0）。

借鉴经典量化流水线的索引管理：
1. 强制构建 MultiIndex (date, asset) 结构，确保所有后续计算在统一索引上对齐。
2. 处理资产增删（IPO/退市）：缺失的 (date, asset) 组合补 NaN，而非隐式缺失。
3. 记录资产增删事件到事件流，供审计。
4. 跨市场/跨资产时，不同交易日历通过 outer join 对齐。

为什么需要：
- 当前 PanelBuilder 用 pivot 转 (T, A) 矩阵。
- 单市场、固定资产集时没问题，但：
  - 跨市场时索引会错位（A 股和美股交易日不同）。
  - 资产增删时 pivot 会产生 NaN 列，后续需额外处理。
  - 多频率数据无法对齐。

本模块不替代 PanelBuilder，而是在它之前做索引标准化。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Set
import polars as pl

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import INDEX_STANDARDIZED

@dataclass
class IndexStandardizationResult:
    """索引标准化结果。"""
    df: pl.DataFrame                    # 标准化后的 DataFrame
    n_dates: int
    n_assets: int
    added_assets: List[str]             # 新增资产（IPO）
    removed_assets: List[str]           # 退市资产
    is_cross_market: bool               # 是否跨市场（交易日历不同）


class MultiIndexManager:
    """
    MultiIndex 标准化管理器。

    用法：
        manager = MultiIndexManager()
        result = manager.standardize(df)
        # result.df 是标准化后的 DataFrame，可直接喂给 PanelBuilder
    """

    def __init__(self,
                 time_field: str = "date",
                 asset_field: str = "asset",
                 event_log: Optional[EventLog] = None):
        self.time_field = time_field
        self.asset_field = asset_field
        self.event_log = event_log or GLOBAL_EVENT_LOG
        # 上一次标准化时的资产集合（用于检测增删）
        self._last_assets: Optional[Set[str]] = None

    def standardize(self, df: pl.DataFrame) -> IndexStandardizationResult:
        """
        标准化 DataFrame 的索引。

        步骤：
        1. 检查 (date, asset) 唯一性
        2. 构建完整日期 × 资产网格（outer join）
        3. 检测资产增删
        4. 记录事件
        """
        if df.height == 0:
            return IndexStandardizationResult(
                df=df, n_dates=0, n_assets=0,
                added_assets=[], removed_assets=[],
                is_cross_market=False,
            )

        # 1. 检查 (date, asset) 唯一性
        dup_check = df.group_by([self.time_field, self.asset_field]).agg(
            pl.len().alias("count")
        )
        duplicates = dup_check.filter(pl.col("count") > 1)
        if duplicates.height > 0:
            raise ValueError(
                f"DataFrame 中 (date, asset) 不唯一，"
                f"有 {duplicates.height} 个重复组合"
            )

        # 2. 提取日期和资产列表
        dates = df[self.time_field].unique().sort()
        assets = df[self.asset_field].unique().sort()
        n_dates = dates.len()
        n_assets = assets.len()

        # 3. 检测资产增删
        current_assets = set(assets.to_list())
        added_assets = []
        removed_assets = []
        if self._last_assets is not None:
            added_assets = sorted(current_assets - self._last_assets)
            removed_assets = sorted(self._last_assets - current_assets)
        self._last_assets = current_assets

        # 4. 构建完整网格（outer join），补 NaN
        # 用 cross join 生成 (date × asset) 完整网格
        full_grid = dates.to_frame().join(
            assets.to_frame(), how="cross"
        )
        standardized = full_grid.join(
            df, on=[self.time_field, self.asset_field], how="left"
        ).sort([self.time_field, self.asset_field])

        # 5. 检测是否跨市场（交易日历不同）
        # 判定：每个资产的有效日期数是否相同
        date_counts = df.group_by(self.asset_field).agg(
            pl.col(self.time_field).n_unique().alias("n_dates")
        )
        unique_counts = date_counts["n_dates"].unique().to_list()
        is_cross_market = len(unique_counts) > 1

        # 6. 记录事件
        self.event_log.append(INDEX_STANDARDIZED, {
            "n_dates": n_dates,
            "n_assets": n_assets,
            "added_assets": added_assets,
            "removed_assets": removed_assets,
            "is_cross_market": is_cross_market,
            "n_rows_before": df.height,
            "n_rows_after": standardized.height,
        })

        return IndexStandardizationResult(
            df=standardized,
            n_dates=n_dates,
            n_assets=n_assets,
            added_assets=added_assets,
            removed_assets=removed_assets,
            is_cross_market=is_cross_market,
        )

    def reset_asset_memory(self) -> None:
        """重置资产记忆（用于新一轮数据的完整标准化）。"""
        self._last_assets = None
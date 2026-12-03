"""
多源数据对齐器（v5.4 多源特征接入）。

关键设计（承接前几轮讨论的"MultiIndexManager 做多源 join"澄清）：

1. MultiIndexManager 做的是"单表索引标准化"（补全 (date, asset) 网格），
   不是多表 join。本模块才是"多表 join"。
2. 正确流程：
   - 以"价量基准表"为基准，用 MultiIndexManager 标准化成完整网格。
   - 其他低频表（财报/估值/资金流）按 (date, asset) left join 到基准上，
     缺失保持 NaN（不 ffill），让下游特征函数自己处理 NaN 语义。
3. 为什么不能各自 standardize 再 join：
   - 如果把财报也 standardize 成日频网格并 ffill，等于把季频财报前视成
     "每天都更新"，这是错误的。财报本来就该是稀疏的。

用法：
    aligner = MultiSourceAligner()
    aligned = aligner.align(
        base_df=price_df,           # 价量（基准）
        aux_dfs={"fundamental": fund_df, "capital_flow": flow_df},
    )
    panel = PanelBuilder().build(aligned)
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
import polars as pl

from quant_swarm.core.data.index_manager import MultiIndexManager
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import MULTI_SOURCE_ALIGNED

@dataclass
class AlignResult:
    """多源对齐结果。"""
    df: pl.DataFrame              # 统一长表
    n_rows: int
    n_dates: int
    n_assets: int
    aux_fields: Dict[str, int]    # {来源名: 贡献的字段数}
    nan_counts: Dict[str, int]    # {字段名: NaN 数量}（低频字段的稀疏度）

    def to_dict(self):
        return {
            "n_rows": self.n_rows,
            "n_dates": self.n_dates,
            "n_assets": self.n_assets,
            "aux_fields": self.aux_fields,
            "nan_counts": self.nan_counts,
        }


class MultiSourceAligner:
    """
    多源对齐器。

    把价量基准表 + 若干低频辅助表 join 成一张统一长表。
    """

    def __init__(
        self,
        time_field: str = "date",
        asset_field: str = "asset",
        event_log: Optional[EventLog] = None,
    ):
        self.time_field = time_field
        self.asset_field = asset_field
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._index_manager = MultiIndexManager(
            time_field=time_field, asset_field=asset_field,
            event_log=self.event_log,
        )

    def align(
        self,
        base_df: pl.DataFrame,
        aux_dfs: Optional[Dict[str, pl.DataFrame]] = None,
    ) -> AlignResult:
        """
        对齐多源数据。

        base_df：价量基准表（long-format，含 date/asset/returns/close/...）
        aux_dfs：{来源名: 低频表}，每个低频表也含 date/asset + 各自的字段。

        返回统一长表。
        """
        aux_dfs = aux_dfs or {}

        # 1) 基准表标准化：补全 (date, asset) 网格
        base_result = self._index_manager.standardize(base_df)
        aligned = base_result.df

        # 2) 逐张低频表 left join（缺失保持 NaN，不 ffill）
        aux_fields: Dict[str, int] = {}
        nan_counts: Dict[str, int] = {}
        for source_name, aux_df in aux_dfs.items():
            aux_cols = [
                c for c in aux_df.columns
                if c not in (self.time_field, self.asset_field)
            ]
            # v5.10：基准表里"整列全 NaN"的字段允许被辅助表真实数据覆盖
            # （如腾讯日线 turnover 全 NaN，baostock 有真实换手率）；
            # 基准表已有真实值的字段仍不被覆盖（不拿低频表冲掉高频价量）。
            overwrite_cols = [
                c for c in aux_cols
                if c in aligned.columns
                and aligned[c].null_count() == aligned.height
            ]
            if overwrite_cols:
                aligned = aligned.drop(overwrite_cols)
            aux_cols = [c for c in aux_cols if c not in aligned.columns]
            if not aux_cols:
                continue
            aux_fields[source_name] = len(aux_cols)
            aligned = aligned.join(
                aux_df.select(
                    [self.time_field, self.asset_field] + aux_cols
                ),
                on=[self.time_field, self.asset_field],
                how="left",
            )
            # 记录稀疏度（低频字段的 NaN 数量）
            for c in aux_cols:
                nan_counts[c] = aligned[c].null_count()

        self.event_log.append(MULTI_SOURCE_ALIGNED, {
            "n_rows": aligned.height,
            "n_sources": 1 + len(aux_dfs),
            "aux_fields": aux_fields,
        })

        return AlignResult(
            df=aligned,
            n_rows=aligned.height,
            n_dates=base_result.n_dates,
            n_assets=base_result.n_assets,
            aux_fields=aux_fields,
            nan_counts=nan_counts,
        )

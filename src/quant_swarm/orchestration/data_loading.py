"""
真实数据加载桥接（v5.7 真实数据接入主链路）。

关键设计：
1. 单一入口：从 L1 物化层（Parquet）加载真实数据 → PanelBuilder → PanelData，
   替代合成数据，作为 Orchestrator 冷启动的数据来源。
2. 数据版本哈希进回测指纹：PanelData.contract_hash 是"契约哈希"（schema 级），
   不足以区分"同一契约下的不同批次数据"。本桥接返回 data_version_hash
   （数据内容级哈希），由调用方注入 ctx，回测事件写进指纹。
3. 不碰 Orchestrator 内部——它已通过 panel 参数解耦数据来源，这里只做
   "数据从哪来"的桥接。

为什么不是随用随查：
- 回测要求 PIT 静态快照 + 可重放；真实数据必须已落盘 L1，本桥接只读 L1。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import polars as pl

from core.data import (
    DataLayout, IngestPipeline, DataSourceRegistry,
    ParquetDataSource, DEFAULT_DATA_CONTRACT,
)
from core.data.aligner import MultiSourceAligner
from core.backtest import PanelData, PanelBuilder
from core.data.index_manager import MultiIndexManager
from core.event_log import EventLog, GLOBAL_EVENT_LOG


# 默认冷启动六源清单（v5.12 固化）：
# 价量基准 + 估值(baostock 供 turnover/pe/pb/ps，FTShare 供 market_cap)
# + 财报 PIT + 资金流。六源缺一不可，才能保住 15/17 特征（含 turnover_acceleration
# 与 main_flow_intensity）。缩源实验结论：去掉 baostock_valuation 会掉
# turnover_acceleration，其余辅助源各掉至少一个特征，故固定六源。
DEFAULT_MULTI_SOURCE = {
    "base": "tencent_price",
    "aux": [
        "baostock_valuation",
        "ftshare_valuation",
        "baostock_fundamental_pit",
        "ftshare_capital_flow",
    ],
}


@dataclass
class LoadedPanel:
    """从 L1 加载的面板 + 数据版本指纹。"""
    panel: PanelData
    data_version_hash: str
    source_id: str
    n_rows: int
    n_dates: int
    n_assets: int

    def to_dict(self):
        return {
            "source_id": self.source_id,
            "data_version_hash": self.data_version_hash,
            "n_rows": self.n_rows,
            "n_dates": self.n_dates,
            "n_assets": self.n_assets,
            "contract_hash": self.panel.contract_hash,
        }


def load_panel_from_parquet(
    source_id: str,
    layout: Optional[DataLayout] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    contract=None,
    event_log: Optional[EventLog] = None,
) -> LoadedPanel:
    """
    从 L1 物化层加载真实数据并构建面板。

    步骤：
    1. IngestPipeline.load_parquet 读回 L1 分区（惰性扫描，可日期过滤）。
    2. MultiIndexManager 标准化（补全 (date, asset) 网格）。
    3. PanelBuilder 构建 PanelData。
    4. 计算数据版本哈希（ParquetDataSource.get_version_hash）。

    返回 LoadedPanel（含 data_version_hash，供回测指纹使用）。
    """
    layout = layout or DataLayout()
    contract = contract or DEFAULT_DATA_CONTRACT
    event_log = event_log or GLOBAL_EVENT_LOG

    pipeline = IngestPipeline(layout, contract=contract, event_log=event_log)
    df = pipeline.load_parquet(source_id, start_date, end_date)

    # 索引标准化（IPO/退市 → 补 NaN，而非隐式缺失）
    manager = MultiIndexManager(
        time_field=contract.time_index_field,
        asset_field=contract.asset_id_field,
        event_log=event_log,
    )
    standardized = manager.standardize(df).df

    # 构建面板
    panel = PanelBuilder(contract).build(standardized)

    # 数据版本哈希（内容级，进回测指纹）
    parquet_dir = layout.source_parquet_dir(source_id)
    source = ParquetDataSource(
        str(parquet_dir), contract=contract, event_log=event_log,
    )
    version_hash = source.get_version_hash(df)

    event_log.append("real_panel_loaded", {
        "source_id": source_id,
        "data_version_hash": version_hash,
        "n_rows": df.height,
        "n_dates": len(panel.dates),
        "n_assets": len(panel.assets),
    })

    return LoadedPanel(
        panel=panel,
        data_version_hash=version_hash,
        source_id=source_id,
        n_rows=df.height,
        n_dates=len(panel.dates),
        n_assets=len(panel.assets),
    )


def load_panel_multi_source(
    base_source_id: str,
    aux_source_ids: Optional[List[str]] = None,
    layout: Optional[DataLayout] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    contract=None,
    event_log: Optional[EventLog] = None,
) -> LoadedPanel:
    """
    多源加载：价量基准源 + 若干低频辅助源 left join 成统一面板（v5.12）。

    与 load_panel_from_parquet 的关系：
    - load_panel_from_parquet 只读单源（价量），是 v5.7 的骨架桥接；
    - 本函数是它的多源扩展，把六源 join（§25 已在脚本验证）端到端接进
      Orchestrator 冷启动主链路——估值/财报 PIT/资金流历史真正进回测。

    步骤：
    1. 读价量基准源（base_source_id）→ MultiIndexManager 标准化为完整网格。
    2. 逐张读辅助源（aux_source_ids），经 MultiSourceAligner.align 做
       (date, asset) left join，低频字段保持稀疏 NaN（不 ffill），
       消除财报/估值的 PIT 前视偏差。
    3. PanelBuilder 构建 PanelData。
    4. data_version_hash 对"对齐后的整张 df"计算，覆盖所有参与源——
       同一价量契约下换/增辅助数据会改变指纹，回测可区分。

    返回 LoadedPanel（含 data_version_hash，供回测指纹）。
    """
    layout = layout or DataLayout()
    contract = contract or DEFAULT_DATA_CONTRACT
    event_log = event_log or GLOBAL_EVENT_LOG

    pipeline = IngestPipeline(layout, contract=contract, event_log=event_log)

    # 1) 价量基准源
    base_df = pipeline.load_parquet(base_source_id, start_date, end_date)

    # 2) 多源对齐（低频表 left join，稀疏 NaN 不 ffill）
    aux_dfs: Dict[str, pl.DataFrame] = {}
    if aux_source_ids:
        for sid in aux_source_ids:
            aux_dfs[sid] = pipeline.load_parquet(sid, start_date, end_date)

    aligner = MultiSourceAligner(
        time_field=contract.time_index_field,
        asset_field=contract.asset_id_field,
        event_log=event_log,
    )
    align_result = aligner.align(base_df, aux_dfs)
    aligned = align_result.df

    # 3) 构建面板
    manager = MultiIndexManager(
        time_field=contract.time_index_field,
        asset_field=contract.asset_id_field,
        event_log=event_log,
    )
    standardized = manager.standardize(aligned).df
    panel = PanelBuilder(contract).build(standardized)

    # 4) 数据版本哈希（内容级，覆盖所有参与源，进回测指纹）
    base_source = ParquetDataSource(
        str(layout.source_parquet_dir(base_source_id)),
        contract=contract, event_log=event_log,
    )
    version_hash = base_source.get_version_hash(aligned)

    source_id = "+".join([base_source_id] + (aux_source_ids or []))

    event_log.append("multi_source_panel_loaded", {
        "source_id": source_id,
        "base_source_id": base_source_id,
        "aux_source_ids": aux_source_ids or [],
        "data_version_hash": version_hash,
        "n_rows": aligned.height,
        "n_dates": len(panel.dates),
        "n_assets": len(panel.assets),
        "aux_fields": align_result.aux_fields,
    })

    return LoadedPanel(
        panel=panel,
        data_version_hash=version_hash,
        source_id=source_id,
        n_rows=aligned.height,
        n_dates=len(panel.dates),
        n_assets=len(panel.assets),
    )


def build_orchestrator_panel(
    loaded: LoadedPanel,
) -> Tuple[PanelData, str]:
    """
    把 LoadedPanel 拆成 Orchestrator 需要的 (panel, data_version_hash)。

    panel 直接注入 Orchestrator(panel=...) 或 run(panel=...)；
    data_version_hash 注入 ctx（回测指纹）。
    """
    return loaded.panel, loaded.data_version_hash



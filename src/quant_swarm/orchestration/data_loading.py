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

from quant_swarm.core.data import (
    DataLayout, IngestPipeline, DataSourceRegistry,
    ParquetDataSource, DEFAULT_DATA_CONTRACT,
)
from quant_swarm.core.data.aligner import MultiSourceAligner
from quant_swarm.core.backtest import PanelData, PanelBuilder
from quant_swarm.core.data.index_manager import MultiIndexManager
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import MULTI_SOURCE_PANEL_LOADED, REAL_PANEL_LOADED

# 默认冷启动数据源（v5.13 收敛为单张融合表）：
# 用户决策（2026-11-29）：数据源数据来自外部、归用户负责，项目不再对
# "数据溯源"负责，只认一张融合表这一个数据源。六源已交叉融合成单一
# `fused` 表（scripts/fuse_sources.py），主链路直接读 fused，不再做六源 join。
# 保留 DEFAULT_MULTI_SOURCE 常量名以兼容旧调用，但其值已改为单源 fused。
FUSED_SOURCE_ID = "fused"

DEFAULT_MULTI_SOURCE = {
    "base": "fused",
    "aux": [],
}

ST_INTERVALS_PATH = ("parquet", "st_intervals", "data.parquet")
# FTShare 结构化 ST 历史优先：50 只/批、带明确起止日与公告日，
# 且已验证比巨潮公告解析更完整（000670 多出 2 段）。独立路径避免
# 仍在运行的巨潮重拉任务覆盖。
ST_FTSHARE_PATH = ("parquet", "st_intervals_ftshare", "data.parquet")


def load_st_intervals(layout: Optional[DataLayout] = None) -> Optional[pl.DataFrame]:
    """从 L1 读取 ST 区间表；文件不存在返回 None（不影响旧链路）。

    优先级：FTShare 结构化历史 > 巨潮公告解析表。
    两者都是非分区单文件，列 asset / start_date / end_date / flag，
    end_date 为 null 表示至今仍 ST。
    """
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
    universe_df: Optional[pl.DataFrame] = None,
    st_intervals: Optional[pl.DataFrame] = None,
) -> LoadedPanel:
    """
    从 L1 物化层加载真实数据并构建面板。

    步骤：
    1. IngestPipeline.load_parquet 读回 L1 分区（惰性扫描，可日期过滤）。
    2. MultiIndexManager 标准化（补全 (date, asset) 网格）。
    3. （可选，v6.23 M3）按 universe_df 过滤未上市/已退市/ST，消除幸存者偏差。
    4. PanelBuilder 构建 PanelData。
    5. 计算数据版本哈希（ParquetDataSource.get_version_hash）。

    返回 LoadedPanel（含 data_version_hash，供回测指纹使用）。

    universe_df：股票池元数据表 (asset, ipo_date, delist_date, is_st, status)，
    传入则启用幸存者偏差过滤。
    st_intervals：巨潮 ST 区间表；None 时自动从 layout 读取（存在即启用）。
    传空表可显式禁用 ST 过滤。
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

    # v6.23 M3 幸存者偏差 + v6.24 逐日 ST 区间过滤（可选，默认自动读 ST 表）
    if st_intervals is None:
        st_intervals = load_st_intervals(layout)
    has_universe = universe_df is not None and universe_df.height > 0
    has_st = st_intervals is not None and st_intervals.height > 0
    if has_universe or has_st:
        from quant_swarm.core.data.universe_source import filter_universe
        standardized = filter_universe(
            standardized,
            universe_df if has_universe else pl.DataFrame(),
            time_field=contract.time_index_field,
            asset_field=contract.asset_id_field,
            st_intervals=st_intervals,
        )

    # 构建面板
    panel = PanelBuilder(contract).build(standardized)

    # 数据版本哈希（内容级，进回测指纹）
    parquet_dir = layout.source_parquet_dir(source_id)
    source = ParquetDataSource(
        str(parquet_dir), contract=contract, event_log=event_log,
    )
    version_hash = source.get_version_hash(df)

    event_log.append(REAL_PANEL_LOADED, {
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
    universe_df: Optional[pl.DataFrame] = None,
    st_intervals: Optional[pl.DataFrame] = None,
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
    4. （v6.24）按 universe_df + ST 区间过滤；ST 表存在时自动启用，
       避免 ST 段（±5% 涨跌停）被按 ±10% 撮合。
    5. data_version_hash 对"实际入面板的 df"计算，覆盖所有参与源及过滤——
       同一价量契约下换/增辅助数据或启用 ST 过滤都会改变指纹。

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

    # 3.5) v6.24：幸存者偏差 + 逐日 ST 区间过滤。
    # 有 ST 表就自动生效——否则 ST 段仍按 ±10% 撮合，回测收益虚高。
    if st_intervals is None:
        st_intervals = load_st_intervals(layout)
    has_universe = universe_df is not None and universe_df.height > 0
    has_st = st_intervals is not None and st_intervals.height > 0
    version_df = aligned
    if has_universe or has_st:
        from quant_swarm.core.data.universe_source import filter_universe
        standardized = filter_universe(
            standardized,
            universe_df if has_universe else pl.DataFrame(),
            time_field=contract.time_index_field,
            asset_field=contract.asset_id_field,
            st_intervals=st_intervals,
        )
        # 指纹必须覆盖实际入面板的数据；否则"过滤前/后"回测无法区分
        version_df = standardized

    panel = PanelBuilder(contract).build(standardized)

    # 4) 数据版本哈希（内容级，覆盖所有参与源，进回测指纹）
    base_source = ParquetDataSource(
        str(layout.source_parquet_dir(base_source_id)),
        contract=contract, event_log=event_log,
    )
    version_hash = base_source.get_version_hash(version_df)

    source_id = "+".join([base_source_id] + (aux_source_ids or []))

    event_log.append(MULTI_SOURCE_PANEL_LOADED, {
        "source_id": source_id,
        "base_source_id": base_source_id,
        "aux_source_ids": aux_source_ids or [],
        "data_version_hash": version_hash,
        "n_rows": aligned.height,
        "n_rows_after_filter": standardized.height,
        "st_filter_applied": has_st,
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



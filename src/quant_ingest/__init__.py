"""quant-ingest：数据接入侧（生产侧）独立包。

阶段 2 起，生产侧从 `quant_swarm.core.data` 物理迁出到本包：

- 依赖方向：本包 → `quant_panel`（中立契约包）；**零 `quant_swarm` 依赖**。
  研究侧不 import 本包；同时接触两侧的只有组合根（scripts / 测试 fixture）。
- 事件名真相源是 `quant_ingest.events`；事件日志经 `quant_ingest.event_sink.EventSink`
  由组合根显式注入（无默认、无全局、缺注入即 `TypeError`）。
- 产物即接口：`ParquetArtifactStore` 写 write-once 产物，`build_panel_artifact`
  把 join / 网格补全 / ST 与股票池过滤 / 指纹与质量全部固化在生产侧。

设计稿见 `docs/data_research_decoupling_design.md`。
"""
from quant_panel import (
    DataContract, FieldSpec,
    DEFAULT_DATA_CONTRACT, DATA_CONTRACT, get_field_types,
    MISSING_POLICY_DROP, MISSING_POLICY_FFILL, MISSING_POLICY_ZERO,
    MISSING_POLICY_NAN, MISSING_POLICY_INTERPOLATE,
    ALL_MISSING_POLICIES,
)
from quant_ingest.event_sink import EventSink
from quant_ingest.synthetic import (
    SyntheticDataGenerator, SyntheticDataConfig,
    SignalConfig, RegimeConfig,
    generate_synthetic_data,
)
from quant_ingest.source import (
    DataSource, DataSourceError, DataValidationError,
    CSVDataSource, APIDataSource,
)
from quant_ingest.version import DataVersion
from quant_ingest.registry import DataSourceRegistry
from quant_ingest.index_manager import (
    MultiIndexManager, IndexStandardizationResult,
)
# v3.9 新增：Parquet 数据源 + manifest + dtype 强制
from quant_ingest.parquet_source import (
    ParquetDataSource, migrate_csv_to_parquet,
)
from quant_ingest.manifest import (
    DataManifest, ManifestBuilder, BatchCommitRecord,
    BatchCommitLog, compute_version_hash,
)
from quant_ingest.dtype_contract import (
    DTypeValidator, DTypeCheckResult, EXPECTED_DTYPES,
)
# v5.4 新增：财报数据源（announce_date PIT）+ 多源对齐器
from quant_ingest.fundamental_source import (
    FundamentalDataSource, _filter_by_announce_date,
)
from quant_ingest.aligner import (
    MultiSourceAligner, AlignResult,
)
# v5.7 新增：数据落盘布局 + 离线导入管线（真实数据接入）
from quant_ingest.layout import DataLayout, DEFAULT_DATA_ROOT
from quant_ingest.ingest import (
    IngestPipeline, IngestResult, ColumnMapping,
    TUSHARE_PRICE_MAPPING, FUNDAMENTAL_MAPPING,
)
# v5.8 新增：悟道 A 股 MCP 数据源（kline 拉取 → 契约长表）
from quant_ingest.wudao_source import (
    WudaoDataSource, WudaoKlineResult,
    fetch_kline_to_long, _normalize_asset,
)
# v5.9 新增：腾讯历史日线数据源（分段拉取 6 年历史）
from quant_ingest.tencent_source import (
    TencentDataSource, FetchStats,
    fetch_history_to_long, _make_segments,
)
# v5.10 新增：历史序列数据源（估值/换手/成交额、财报 PIT、资金流）
from quant_ingest.baostock_source import (
    BaostockDataSource, BaostockFetchStats,
    _to_bs_code as _baostock_code,
)
from quant_ingest.eastmoney_flow_source import (
    EastmoneyFlowDataSource, FlowFetchStats,
    _to_secid as _eastmoney_secid,
)
# v5.11 新增：FTShare MCP 数据源（估值/市值 + 资金流，分页拉取）
from quant_ingest.ftshare_source import (
    FTShareDataSource, FTShareFetchStats, TOOL_SPECS,
    load_api_key as _ftshare_api_key, _to_asset as _ftshare_asset,
)
# v6.23 新增：股票池/行业/股息静态数据源（幸存者偏差修正 + 中性化 + 红利因子）
from quant_ingest.universe_source import (
    UniverseDataSource, IndustryDataSource, DividendDataSource,
    UniverseRecord, filter_universe,
)
# 解耦边界：生产侧产物构建与只读打开（研究侧只拿到 quant_panel 的抽象）
from quant_ingest.panel_builder import PanelBuilder
from quant_ingest.artifact_store import ParquetArtifactStore
from quant_ingest.panel_artifact import (
    build_panel_artifact, BUILDER_VERSION as PANEL_BUILDER_VERSION,
    DEFAULT_BASE_SOURCE_ID,
)
from quant_ingest.st_intervals import (
    load_st_intervals, ST_INTERVALS_PATH, ST_FTSHARE_PATH,
)
# 阶段 3：产物 catalog 与探索态保留/回收
from quant_ingest.catalog import (
    ArtifactCatalog, ArtifactRetentionPolicy, CatalogEntry,
    ReclaimCandidate, ReclaimPlan,
)

__version__ = "0.1.0"

__all__ = [
    # 契约（中立包 re-export）
    "DataContract", "FieldSpec",
    "DEFAULT_DATA_CONTRACT", "DATA_CONTRACT", "get_field_types",
    "MISSING_POLICY_DROP", "MISSING_POLICY_FFILL", "MISSING_POLICY_ZERO",
    "MISSING_POLICY_NAN", "MISSING_POLICY_INTERPOLATE",
    "ALL_MISSING_POLICIES",
    # 事件日志注入接口
    "EventSink",
    # 合成数据
    "SyntheticDataGenerator", "SyntheticDataConfig",
    "SignalConfig", "RegimeConfig",
    "generate_synthetic_data",
    # 数据源
    "DataSource", "DataSourceError", "DataValidationError",
    "CSVDataSource", "APIDataSource",
    # 版本 / 注册表
    "DataVersion", "DataSourceRegistry",
    # MultiIndex 标准化
    "MultiIndexManager", "IndexStandardizationResult",
    # v3.9 新增：Parquet
    "ParquetDataSource", "migrate_csv_to_parquet",
    "DataManifest", "ManifestBuilder", "BatchCommitRecord",
    "BatchCommitLog", "compute_version_hash",
    "DTypeValidator", "DTypeCheckResult", "EXPECTED_DTYPES",
    # v5.4 新增：财报数据源 + 多源对齐器
    "FundamentalDataSource", "MultiSourceAligner", "AlignResult",
    # v5.7 新增：落盘布局 + 离线导入管线
    "DataLayout", "DEFAULT_DATA_ROOT",
    "IngestPipeline", "IngestResult", "ColumnMapping",
    "TUSHARE_PRICE_MAPPING", "FUNDAMENTAL_MAPPING",
    # v5.8 新增：悟道 A 股 MCP 数据源
    "WudaoDataSource", "WudaoKlineResult",
    "fetch_kline_to_long", "_normalize_asset",
    # v5.9 新增：腾讯历史日线数据源
    "TencentDataSource", "FetchStats",
    "fetch_history_to_long", "_make_segments",
    # v5.10 新增：历史序列数据源
    "BaostockDataSource", "BaostockFetchStats",
    "EastmoneyFlowDataSource", "FlowFetchStats",
    # v5.11 新增：FTShare MCP 数据源
    "FTShareDataSource", "FTShareFetchStats", "TOOL_SPECS",
    # v6.23 新增：股票池/行业/股息静态数据源
    "UniverseDataSource", "IndustryDataSource", "DividendDataSource",
    "UniverseRecord", "filter_universe",
    # 解耦边界：产物构建 / 只读打开
    "PanelBuilder", "ParquetArtifactStore",
    "build_panel_artifact", "PANEL_BUILDER_VERSION", "DEFAULT_BASE_SOURCE_ID",
    "load_st_intervals", "ST_INTERVALS_PATH", "ST_FTSHARE_PATH",
    # 产物 catalog 与保留/回收
    "ArtifactCatalog", "ArtifactRetentionPolicy", "CatalogEntry",
    "ReclaimCandidate", "ReclaimPlan",
]

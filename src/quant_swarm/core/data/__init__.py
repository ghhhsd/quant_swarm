"""
core.data 包入口。

re-export 数据层所有公开接口。下游通过 core.data 访问，
不直接 import 子模块。
"""
from quant_swarm.core.data.contract import (
    DataContract, FieldSpec,
    DEFAULT_DATA_CONTRACT, DATA_CONTRACT, get_field_types,
    MISSING_POLICY_DROP, MISSING_POLICY_FFILL, MISSING_POLICY_ZERO,
    MISSING_POLICY_NAN, MISSING_POLICY_INTERPOLATE,
    ALL_MISSING_POLICIES,
)
from quant_swarm.core.data.synthetic import (
    SyntheticDataGenerator, SyntheticDataConfig,
    SignalConfig, RegimeConfig,
    generate_synthetic_data,
)
from quant_swarm.core.data.source import (
    DataSource, DataSourceError, DataValidationError,
    CSVDataSource, APIDataSource,
)
from quant_swarm.core.data.version import DataVersion
from quant_swarm.core.data.registry import DataSourceRegistry
from quant_swarm.core.data.index_manager import (
    MultiIndexManager, IndexStandardizationResult,
)
# v3.9 新增：Parquet 数据源 + manifest + dtype 强制
from quant_swarm.core.data.parquet_source import (
    ParquetDataSource, migrate_csv_to_parquet,
)
from quant_swarm.core.data.manifest import (
    DataManifest, ManifestBuilder, BatchCommitRecord,
    BatchCommitLog, compute_version_hash,
)
from quant_swarm.core.data.dtype_contract import (
    DTypeValidator, DTypeCheckResult, EXPECTED_DTYPES,
)
# v5.4 新增：财报数据源（announce_date PIT）+ 多源对齐器
from quant_swarm.core.data.fundamental_source import (
    FundamentalDataSource, _filter_by_announce_date,
)
from quant_swarm.core.data.aligner import (
    MultiSourceAligner, AlignResult,
)
# v5.7 新增：数据落盘布局 + 离线导入管线（真实数据接入）
from quant_swarm.core.data.layout import DataLayout, DEFAULT_DATA_ROOT
from quant_swarm.core.data.ingest import (
    IngestPipeline, IngestResult, ColumnMapping,
    TUSHARE_PRICE_MAPPING, FUNDAMENTAL_MAPPING,
)
# v5.8 新增：悟道 A 股 MCP 数据源（kline 拉取 → 契约长表）
from quant_swarm.core.data.wudao_source import (
    WudaoDataSource, WudaoKlineResult,
    fetch_kline_to_long, _normalize_asset,
)
# v5.9 新增：腾讯历史日线数据源（分段拉取 6 年历史）
from quant_swarm.core.data.tencent_source import (
    TencentDataSource, FetchStats,
    fetch_history_to_long, _make_segments,
)
# v5.10 新增：历史序列数据源（估值/换手/成交额、财报 PIT、资金流）
from quant_swarm.core.data.baostock_source import (
    BaostockDataSource, BaostockFetchStats,
    _to_bs_code as _baostock_code,
)
from quant_swarm.core.data.eastmoney_flow_source import (
    EastmoneyFlowDataSource, FlowFetchStats,
    _to_secid as _eastmoney_secid,
)
# v5.11 新增：FTShare MCP 数据源（估值/市值 + 资金流，分页拉取）
from quant_swarm.core.data.ftshare_source import (
    FTShareDataSource, FTShareFetchStats, TOOL_SPECS,
    load_api_key as _ftshare_api_key, _to_asset as _ftshare_asset,
)
# v6.23 新增：股票池/行业/股息静态数据源（幸存者偏差修正 + 中性化 + 红利因子）
from quant_swarm.core.data.universe_source import (
    UniverseDataSource, IndustryDataSource, DividendDataSource,
    UniverseRecord, filter_universe,
)
# 解耦边界：生产侧产物构建与只读打开（研究侧只拿到 quant_panel 的抽象）
from quant_swarm.core.data.panel_builder import PanelBuilder
from quant_swarm.core.data.artifact_store import ParquetArtifactStore
from quant_swarm.core.data.panel_artifact import (
    build_panel_artifact, BUILDER_VERSION as PANEL_BUILDER_VERSION,
    DEFAULT_BASE_SOURCE_ID,
)
from quant_swarm.core.data.st_intervals import (
    load_st_intervals, ST_INTERVALS_PATH, ST_FTSHARE_PATH,
)

__all__ = [
    # 契约
    "DataContract", "FieldSpec",
    "DEFAULT_DATA_CONTRACT", "DATA_CONTRACT", "get_field_types",
    "MISSING_POLICY_DROP", "MISSING_POLICY_FFILL", "MISSING_POLICY_ZERO",
    "MISSING_POLICY_NAN", "MISSING_POLICY_INTERPOLATE",
    "ALL_MISSING_POLICIES",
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
]
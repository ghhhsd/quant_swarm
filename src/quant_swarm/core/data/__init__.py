"""
core.data 包入口。

re-export 数据层所有公开接口。下游通过 core.data 访问，
不直接 import 子模块。
"""
from core.data.contract import (
    DataContract, FieldSpec,
    DEFAULT_DATA_CONTRACT, DATA_CONTRACT, get_field_types,
    MISSING_POLICY_DROP, MISSING_POLICY_FFILL, MISSING_POLICY_ZERO,
    MISSING_POLICY_NAN, MISSING_POLICY_INTERPOLATE,
    ALL_MISSING_POLICIES,
)
from core.data.synthetic import (
    SyntheticDataGenerator, SyntheticDataConfig,
    SignalConfig, RegimeConfig,
    generate_synthetic_data,
)
from core.data.source import (
    DataSource, DataSourceError, DataValidationError,
    CSVDataSource, APIDataSource,
)
from core.data.version import DataVersion
from core.data.registry import DataSourceRegistry
from core.data.index_manager import (
    MultiIndexManager, IndexStandardizationResult,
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
    # v3.6 新增：MultiIndex 标准化
    "MultiIndexManager", "IndexStandardizationResult",
]
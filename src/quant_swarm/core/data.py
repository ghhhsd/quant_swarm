"""
core/data.py — 数据层统一入口（re-export）。

所有下游层通过此文件访问数据层，不直接 import 子模块。
"""
from core.data import (
    DataContract, FieldSpec,
    DEFAULT_DATA_CONTRACT, DATA_CONTRACT, get_field_types,
    MISSING_POLICY_DROP, MISSING_POLICY_FFILL, MISSING_POLICY_ZERO,
    MISSING_POLICY_NAN, MISSING_POLICY_INTERPOLATE,
    ALL_MISSING_POLICIES,
    SyntheticDataGenerator, SyntheticDataConfig,
    SignalConfig, RegimeConfig,
    generate_synthetic_data,
    DataSource, DataSourceError, DataValidationError,
    CSVDataSource, APIDataSource,
    DataVersion, DataSourceRegistry,
)

__all__ = [
    "DataContract", "FieldSpec",
    "DEFAULT_DATA_CONTRACT", "DATA_CONTRACT", "get_field_types",
    "MISSING_POLICY_DROP", "MISSING_POLICY_FFILL", "MISSING_POLICY_ZERO",
    "MISSING_POLICY_NAN", "MISSING_POLICY_INTERPOLATE",
    "ALL_MISSING_POLICIES",
    "SyntheticDataGenerator", "SyntheticDataConfig",
    "SignalConfig", "RegimeConfig",
    "generate_synthetic_data",
    "DataSource", "DataSourceError", "DataValidationError",
    "CSVDataSource", "APIDataSource",
    "DataVersion", "DataSourceRegistry",
]
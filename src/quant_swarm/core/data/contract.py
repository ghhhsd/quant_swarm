"""数据契约薄 shim（生产侧与历史测试用）。

契约本体已迁至中立包 `quant_panel`。研究侧模块**必须直接 import
quant_panel**，不得经由本模块——`tests/architecture` 的架构断言会检出
研究侧对 `quant_swarm.core.data` 的任何 import。
"""
from quant_panel.contract import (  # noqa: F401
    FieldSpec, CaliberField, DataContract,
    DEFAULT_DATA_CONTRACT, DATA_CONTRACT, get_field_types,
    MISSING_POLICY_DROP, MISSING_POLICY_FFILL, MISSING_POLICY_ZERO,
    MISSING_POLICY_NAN, MISSING_POLICY_INTERPOLATE, ALL_MISSING_POLICIES,
    CALIBER_ADJUST_MODE, CALIBER_SOURCE_ID, CALIBER_COVERAGE,
    CALIBER_PIT_DATE,
)

__all__ = [
    "FieldSpec", "CaliberField", "DataContract",
    "DEFAULT_DATA_CONTRACT", "DATA_CONTRACT", "get_field_types",
    "MISSING_POLICY_DROP", "MISSING_POLICY_FFILL", "MISSING_POLICY_ZERO",
    "MISSING_POLICY_NAN", "MISSING_POLICY_INTERPOLATE",
    "ALL_MISSING_POLICIES",
    "CALIBER_ADJUST_MODE", "CALIBER_SOURCE_ID", "CALIBER_COVERAGE",
    "CALIBER_PIT_DATE",
]

"""三态语义薄 shim（向后兼容转发，v6.25 续·任务 4）。

三态的真实实现已下沉到中立包 `quant_panel.tristate`（数据/值的通用语义，
生产侧 `quant_ingest` 与研究侧共同依赖）。本模块仅做转发，保证既有
`from quant_swarm.core.tristate import Some, Missing, ...` 零改动。

新代码应直接 `from quant_panel import Some, Missing, Unavailable, ...`。
"""
from quant_panel.tristate import (  # noqa: F401
    Some, Missing, Unavailable,
    TriState, TriStateError,
    some, missing, unavailable,
    is_some, is_missing, is_unavailable,
    unwrap, value_or, map_value,
)

__all__ = [
    "Some", "Missing", "Unavailable",
    "TriState", "TriStateError",
    "some", "missing", "unavailable",
    "is_some", "is_missing", "is_unavailable",
    "unwrap", "value_or", "map_value",
]

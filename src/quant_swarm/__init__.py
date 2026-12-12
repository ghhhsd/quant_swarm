"""
quant_swarm 包入口。

版本信息 + 常用接口 re-export。
"""
__version__ = "6.24.0"

from quant_swarm.core.config import GLOBAL_KERNEL, GLOBAL_THRESHOLDS
from quant_swarm.core.event_log import SqliteEventLog

__all__ = [
    "__version__",
    "GLOBAL_KERNEL", "GLOBAL_THRESHOLDS",
    "SqliteEventLog",
]

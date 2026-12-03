"""
quant_swarm 包入口。

版本信息 + 常用接口 re-export。
"""
__version__ = "3.1.0"

from quant_swarm.core.config import GLOBAL_KERNEL, GLOBAL_THRESHOLDS
from quant_swarm.core.event_log import GLOBAL_EVENT_LOG

__all__ = [
    "__version__",
    "GLOBAL_KERNEL", "GLOBAL_THRESHOLDS", "GLOBAL_EVENT_LOG",
]
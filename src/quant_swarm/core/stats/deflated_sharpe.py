"""薄 shim：转发到独立 quant_stats 包（v2 §7 阶段 2 独立发包）。

纯函数实现已迁至顶层 quant_stats.deflated_sharpe，本模块保持
`from quant_swarm.core.stats.deflated_sharpe import X` 的既有调用零改动。
"""
from quant_stats.deflated_sharpe import *  # noqa: F401,F403

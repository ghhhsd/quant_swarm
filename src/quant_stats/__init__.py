"""兼容 shim：统计纯函数真相源已迁至 qstats（Q89 G1a）。

本包保留仅为既有 `from quant_stats import X` 调用零改动；
新代码应直接使用 qstats。所有导出对象与 qstats 同一（非副本）。
"""
from qstats import *  # noqa: F401,F403
from qstats import __all__  # noqa: F401

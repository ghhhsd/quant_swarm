"""兼容 shim：中立契约包真相源已迁至 qpanel（Q89 G1b）。

本包保留仅为既有 `from quant_panel import X` 调用零改动；
新代码应直接使用 qpanel。所有导出对象与 qpanel 同一（非副本）。
"""
from qpanel import *  # noqa: F401,F403
from qpanel import __all__  # noqa: F401

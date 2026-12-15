"""兼容 shim：生产侧数据包真相源已迁至 qdata（Q89 G1c）。

本包保留仅为既有 `from quant_ingest import X` 调用零改动；
新代码应直接使用 qdata。所有导出对象与 qdata 同一（非副本）。
"""
from qdata import *  # noqa: F401,F403
from qdata import __all__  # noqa: F401

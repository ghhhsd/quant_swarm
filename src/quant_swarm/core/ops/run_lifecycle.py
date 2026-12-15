"""兼容 shim：运行生命周期真相源已迁至 qops.ops.run_lifecycle（Q89 G5）。

旧路径 `from quant_swarm.core.ops.run_lifecycle import X` 零改动，对象/值同一。
"""
import sys as _ql_sys
from qops.ops import run_lifecycle as _ql_src

def __getattr__(name):
    return getattr(_ql_src, name)

_ql_sys.modules[__name__].__dict__.update(
    {k: v for k, v in vars(_ql_src).items()
     if not k.startswith("__") and k not in {"__getattr__", "_ql_sys", "_ql_src"}})

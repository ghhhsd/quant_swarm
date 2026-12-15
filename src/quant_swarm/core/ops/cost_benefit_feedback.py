"""兼容 shim：成本收益反馈真相源已迁至 qops.ops.cost_benefit_feedback（Q89 G5）。

旧路径 `from quant_swarm.core.ops.cost_benefit_feedback import X` 零改动，对象/值同一。
"""
import sys as _ql_sys
from qops.ops import cost_benefit_feedback as _ql_src

def __getattr__(name):
    return getattr(_ql_src, name)

_ql_sys.modules[__name__].__dict__.update(
    {k: v for k, v in vars(_ql_src).items()
     if not k.startswith("__") and k not in {"__getattr__", "_ql_sys", "_ql_src"}})

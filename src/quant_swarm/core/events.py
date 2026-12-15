"""兼容 shim：事件名真相源已迁至 qledger.events（Q89 G0b）。

所有事件常量（含动态 ALL_EVENTS / __all__）转发到 qledger.events，
对象/值同一；既有 `from quant_swarm.core.events import X` 零改动。
"""
import sys as _ql_sys
from qledger import events as _ql_src
def __getattr__(name):
    return getattr(_ql_src, name)
_ql_sys.modules[__name__].__dict__.update(
    {k: v for k, v in vars(_ql_src).items()
     if not k.startswith("__") and k not in {"__getattr__", "_ql_sys", "_ql_src"}})

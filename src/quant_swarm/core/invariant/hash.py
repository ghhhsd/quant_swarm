"""兼容 shim：规范哈希真相源已迁至 qledger.hash（Q89 G0a）。"""
import sys as _ql_sys
from qledger import hash as _ql_src
def __getattr__(name):
    return getattr(_ql_src, name)
_ql_sys.modules[__name__].__dict__.update(
    {k: v for k, v in vars(_ql_src).items()
     if not k.startswith("__") and k not in {"__getattr__", "_ql_sys", "_ql_src"}})

"""兼容 shim：l7_agent_evolution.quarterly_reflector 真相源已迁至 qagents.l7_agent_evolution.quarterly_reflector（Q90）。

旧路径导入零改动，对象/值同一。
"""
import sys as _ql_sys
import importlib as _ql_imp
_ql_src = _ql_imp.import_module("qagents.l7_agent_evolution.quarterly_reflector")
def __getattr__(name):
    return getattr(_ql_src, name)
_ql_sys.modules[__name__].__dict__.update(
    {k: v for k, v in vars(_ql_src).items()
     if not k.startswith("__") and k not in {"__getattr__", "_ql_sys", "_ql_imp", "_ql_src"}})

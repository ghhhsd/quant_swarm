"""兼容 shim：转发到 qkernel.l4_sandbox.sandbox（Q90 G2 全量；旧路径零行为变更）。"""
import importlib as _ql_imp
import sys as _ql_sys
_ql_src = _ql_imp.import_module("qkernel.l4_sandbox.sandbox")


def __getattr__(name):
    return getattr(_ql_src, name)


_ql_sys.modules[__name__].__dict__.update(
    {k: v for k, v in vars(_ql_src).items()
     if not k.startswith("__") and k not in {"__getattr__", "_ql_imp", "_ql_sys", "_ql_src"}})

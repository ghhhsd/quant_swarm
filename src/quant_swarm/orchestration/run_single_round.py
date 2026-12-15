"""兼容 shim：转发到 qorchestrator.run_single_round（Q90 G3 收尾；旧路径零行为变更）。"""
import importlib as _ql_imp
import sys as _ql_sys
_ql_src = _ql_imp.import_module("qorchestrator.run_single_round")


def __getattr__(name):
    return getattr(_ql_src, name)


_ql_sys.modules[__name__].__dict__.update(
    {k: v for k, v in vars(_ql_src).items()
     if not k.startswith("__") and k not in {"__getattr__", "_ql_imp", "_ql_sys", "_ql_src"}})

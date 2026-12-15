"""Compatibility shim: truth source is qagents.tool.contract."""
import importlib
_src = importlib.import_module("qagents.tool.contract")
def __getattr__(name):
    return getattr(_src, name)

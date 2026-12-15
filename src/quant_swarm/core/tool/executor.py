"""Compatibility shim: truth source is qagents.tool.executor."""
import importlib
_src = importlib.import_module("qagents.tool.executor")
def __getattr__(name):
    return getattr(_src, name)

"""Compatibility shim: truth source is qagents.tool.registry."""
import importlib
_src = importlib.import_module("qagents.tool.registry")
def __getattr__(name):
    return getattr(_src, name)

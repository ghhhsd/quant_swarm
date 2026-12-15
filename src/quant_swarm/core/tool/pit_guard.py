"""Compatibility shim: truth source is qagents.tool.pit_guard."""
import importlib
_src = importlib.import_module("qagents.tool.pit_guard")
def __getattr__(name):
    return getattr(_src, name)

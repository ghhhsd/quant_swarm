"""Compatibility shim: truth source is qagents.l6_skillstore.fast_loop."""
import importlib
_src = importlib.import_module("qagents.l6_skillstore.fast_loop")
def __getattr__(name):
    return getattr(_src, name)

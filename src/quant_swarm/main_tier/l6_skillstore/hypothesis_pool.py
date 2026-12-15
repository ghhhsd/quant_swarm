"""Compatibility shim: truth source is qagents.l6_skillstore.hypothesis_pool."""
import importlib
_src = importlib.import_module("qagents.l6_skillstore.hypothesis_pool")
def __getattr__(name):
    return getattr(_src, name)

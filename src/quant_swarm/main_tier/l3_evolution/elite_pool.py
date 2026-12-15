"""Compatibility shim: truth source is qagents.l3_evolution.elite_pool."""
import importlib
_src = importlib.import_module("qagents.l3_evolution.elite_pool")
def __getattr__(name):
    return getattr(_src, name)

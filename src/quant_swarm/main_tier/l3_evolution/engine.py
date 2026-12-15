"""Compatibility shim: truth source is qagents.l3_evolution.engine."""
import importlib
_src = importlib.import_module("qagents.l3_evolution.engine")
def __getattr__(name):
    return getattr(_src, name)

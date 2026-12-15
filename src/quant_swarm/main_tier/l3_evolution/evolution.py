"""Compatibility shim: truth source is qagents.l3_evolution.evolution."""
import importlib
_src = importlib.import_module("qagents.l3_evolution.evolution")
def __getattr__(name):
    return getattr(_src, name)

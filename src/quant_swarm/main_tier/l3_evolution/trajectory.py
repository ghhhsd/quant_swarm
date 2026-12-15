"""Compatibility shim: truth source is qagents.l3_evolution.trajectory."""
import importlib
_src = importlib.import_module("qagents.l3_evolution.trajectory")
def __getattr__(name):
    return getattr(_src, name)

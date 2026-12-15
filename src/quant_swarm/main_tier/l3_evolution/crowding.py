"""Compatibility shim: truth source is qagents.l3_evolution.crowding."""
import importlib
_src = importlib.import_module("qagents.l3_evolution.crowding")
def __getattr__(name):
    return getattr(_src, name)

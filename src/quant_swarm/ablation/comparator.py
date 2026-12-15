"""Compatibility shim: truth source is qagents.ablation.comparator."""
import importlib
_src = importlib.import_module("qagents.ablation.comparator")
def __getattr__(name):
    return getattr(_src, name)

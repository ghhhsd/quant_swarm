"""Compatibility shim: truth source is qagents.ablation.promotion."""
import importlib
_src = importlib.import_module("qagents.ablation.promotion")
def __getattr__(name):
    return getattr(_src, name)

"""Compatibility shim: truth source is qagents.ablation.falsifiable_baseline."""
import importlib
_src = importlib.import_module("qagents.ablation.falsifiable_baseline")
def __getattr__(name):
    return getattr(_src, name)

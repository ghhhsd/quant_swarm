"""Compatibility shim: truth source is qagents.ablation.runner."""
import importlib
_src = importlib.import_module("qagents.ablation.runner")
def __getattr__(name):
    return getattr(_src, name)

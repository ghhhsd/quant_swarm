"""Compatibility shim: truth source is qagents.ablation.minimal_kernel."""
import importlib
_src = importlib.import_module("qagents.ablation.minimal_kernel")
def __getattr__(name):
    return getattr(_src, name)

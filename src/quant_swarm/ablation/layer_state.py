"""Compatibility shim: truth source is qagents.ablation.layer_state."""
import importlib
_src = importlib.import_module("qagents.ablation.layer_state")
def __getattr__(name):
    return getattr(_src, name)

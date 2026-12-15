"""Compatibility shim: truth source is qkernel.ablation.layer_switch."""
import importlib
_src = importlib.import_module("qkernel.ablation.layer_switch")
def __getattr__(name):
    return getattr(_src, name)

"""Compatibility shim: truth source is qkernel.ablation.power_analysis."""
import importlib
_src = importlib.import_module("qkernel.ablation.power_analysis")
def __getattr__(name):
    return getattr(_src, name)

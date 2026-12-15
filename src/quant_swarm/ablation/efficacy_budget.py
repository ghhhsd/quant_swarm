"""Compatibility shim: truth source is qkernel.ablation.efficacy_budget."""
import importlib
_src = importlib.import_module("qkernel.ablation.efficacy_budget")
def __getattr__(name):
    return getattr(_src, name)

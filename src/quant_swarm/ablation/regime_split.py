"""Compatibility shim: truth source is qkernel.ablation.regime_split."""
import importlib
_src = importlib.import_module("qkernel.ablation.regime_split")
def __getattr__(name):
    return getattr(_src, name)

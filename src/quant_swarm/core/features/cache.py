"""Compatibility shim: truth source is qkernel.features.cache."""
import importlib
_src = importlib.import_module("qkernel.features.cache")
def __getattr__(name):
    return getattr(_src, name)

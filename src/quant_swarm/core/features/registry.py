"""Compatibility shim: truth source is qkernel.features.registry."""
import importlib
_src = importlib.import_module("qkernel.features.registry")
def __getattr__(name):
    return getattr(_src, name)

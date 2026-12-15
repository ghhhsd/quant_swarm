"""Compatibility shim: truth source is qkernel.features.resolver."""
import importlib
_src = importlib.import_module("qkernel.features.resolver")
def __getattr__(name):
    return getattr(_src, name)

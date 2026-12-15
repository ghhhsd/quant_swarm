"""Compatibility shim: truth source is qkernel.features.library."""
import importlib
_src = importlib.import_module("qkernel.features.library")
def __getattr__(name):
    return getattr(_src, name)

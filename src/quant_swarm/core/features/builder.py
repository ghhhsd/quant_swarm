"""Compatibility shim: truth source is qkernel.features.builder."""
import importlib
_src = importlib.import_module("qkernel.features.builder")
def __getattr__(name):
    return getattr(_src, name)

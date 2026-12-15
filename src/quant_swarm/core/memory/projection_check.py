"""Compatibility shim: truth source is qledger.memory.projection_check."""
import importlib
_src = importlib.import_module("qledger.memory.projection_check")
def __getattr__(name):
    return getattr(_src, name)

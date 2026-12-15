"""Compatibility shim: truth source is qledger.memory.factor_memory."""
import importlib
_src = importlib.import_module("qledger.memory.factor_memory")
def __getattr__(name):
    return getattr(_src, name)

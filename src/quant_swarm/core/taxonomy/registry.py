"""Compatibility shim: truth source is qledger.taxonomy.registry."""
import importlib
_src = importlib.import_module("qledger.taxonomy.registry")
def __getattr__(name):
    return getattr(_src, name)

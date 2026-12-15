"""Compatibility shim: truth source is qledger.config."""
import importlib
_src = importlib.import_module("qledger.config")
def __getattr__(name):
    return getattr(_src, name)

"""Compatibility shim: truth source is qledger.session.projection."""
import importlib
_src = importlib.import_module("qledger.session.projection")
def __getattr__(name):
    return getattr(_src, name)

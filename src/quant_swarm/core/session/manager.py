"""Compatibility shim: truth source is qledger.session.manager."""
import importlib
_src = importlib.import_module("qledger.session.manager")
def __getattr__(name):
    return getattr(_src, name)

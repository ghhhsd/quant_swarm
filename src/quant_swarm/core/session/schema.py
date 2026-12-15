"""Compatibility shim: truth source is qledger.session.schema."""
import importlib
_src = importlib.import_module("qledger.session.schema")
def __getattr__(name):
    return getattr(_src, name)

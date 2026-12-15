"""Compatibility shim: truth source is qledger.threshold_commit."""
import importlib
_src = importlib.import_module("qledger.threshold_commit")
def __getattr__(name):
    return getattr(_src, name)

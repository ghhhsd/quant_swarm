"""Compatibility shim: truth source is qledger.stats.post_hoc."""
import importlib
_src = importlib.import_module("qledger.stats.post_hoc")
def __getattr__(name):
    return getattr(_src, name)

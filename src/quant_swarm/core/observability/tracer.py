"""Compatibility shim: truth source is qledger.observability.tracer."""
import importlib
_src = importlib.import_module("qledger.observability.tracer")
def __getattr__(name):
    return getattr(_src, name)

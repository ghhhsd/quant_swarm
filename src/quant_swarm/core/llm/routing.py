"""Compatibility shim: truth source is qllm.routing."""
import importlib
_src = importlib.import_module("qllm.routing")
def __getattr__(name):
    return getattr(_src, name)
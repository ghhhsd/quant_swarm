"""Compatibility shim: truth source is qllm.cache."""
import importlib
_src = importlib.import_module("qllm.cache")
def __getattr__(name):
    return getattr(_src, name)
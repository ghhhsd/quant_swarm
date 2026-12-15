"""Compatibility shim: truth source is qllm.errors."""
import importlib
_src = importlib.import_module("qllm.errors")
def __getattr__(name):
    return getattr(_src, name)
"""Compatibility shim: truth source is qllm.__init__."""
import importlib
_src = importlib.import_module("qllm.__init__")
def __getattr__(name):
    return getattr(_src, name)
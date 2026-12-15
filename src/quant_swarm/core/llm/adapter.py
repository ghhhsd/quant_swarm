"""Compatibility shim: truth source is qllm.adapter."""
import importlib
_src = importlib.import_module("qllm.adapter")
def __getattr__(name):
    return getattr(_src, name)
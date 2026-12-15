"""Compatibility shim: truth source is qllm.config."""
import importlib
_src = importlib.import_module("qllm.config")
def __getattr__(name):
    return getattr(_src, name)
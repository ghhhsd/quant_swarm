"""Compatibility shim: truth source is qllm.rate_limiter."""
import importlib
_src = importlib.import_module("qllm.rate_limiter")
def __getattr__(name):
    return getattr(_src, name)
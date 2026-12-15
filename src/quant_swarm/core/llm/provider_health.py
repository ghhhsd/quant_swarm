"""Compatibility shim: truth source is qllm.provider_health."""
import importlib
_src = importlib.import_module("qllm.provider_health")
def __getattr__(name):
    return getattr(_src, name)
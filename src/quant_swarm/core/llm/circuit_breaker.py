"""Compatibility shim: truth source is qllm.circuit_breaker."""
import importlib
_src = importlib.import_module("qllm.circuit_breaker")
def __getattr__(name):
    return getattr(_src, name)
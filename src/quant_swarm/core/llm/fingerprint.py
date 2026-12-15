"""Compatibility shim: truth source is qllm.fingerprint."""
import importlib
_src = importlib.import_module("qllm.fingerprint")
def __getattr__(name):
    return getattr(_src, name)
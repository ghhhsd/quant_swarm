"""Compatibility shim: truth source is qllm.audited_client."""
import importlib
_src = importlib.import_module("qllm.audited_client")
def __getattr__(name):
    return getattr(_src, name)
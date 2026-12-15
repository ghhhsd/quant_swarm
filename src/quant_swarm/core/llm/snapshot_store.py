"""Compatibility shim: truth source is qllm.snapshot_store."""
import importlib
_src = importlib.import_module("qllm.snapshot_store")
def __getattr__(name):
    return getattr(_src, name)
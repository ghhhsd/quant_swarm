"""Compatibility shim: truth source is qllm.model_lineage."""
import importlib
_src = importlib.import_module("qllm.model_lineage")
def __getattr__(name):
    return getattr(_src, name)
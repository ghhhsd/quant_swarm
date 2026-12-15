"""Compatibility shim: truth source is qllm.cost_tracker."""
import importlib
_src = importlib.import_module("qllm.cost_tracker")
def __getattr__(name):
    return getattr(_src, name)
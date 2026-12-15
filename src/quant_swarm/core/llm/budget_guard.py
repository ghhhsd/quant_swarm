"""Compatibility shim: truth source is qllm.budget_guard."""
import importlib
_src = importlib.import_module("qllm.budget_guard")
def __getattr__(name):
    return getattr(_src, name)
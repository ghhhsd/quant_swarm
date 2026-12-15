"""Compatibility shim: truth source is qkernel.research.research_policy."""
import importlib
_src = importlib.import_module("qkernel.research.research_policy")
def __getattr__(name):
    return getattr(_src, name)

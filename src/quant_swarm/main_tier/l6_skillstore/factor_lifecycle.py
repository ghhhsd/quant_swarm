"""Compatibility shim: truth source is qagents.l6_skillstore.factor_lifecycle."""
import importlib
_src = importlib.import_module("qagents.l6_skillstore.factor_lifecycle")
def __getattr__(name):
    return getattr(_src, name)

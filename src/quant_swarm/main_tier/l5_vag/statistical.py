"""Compatibility shim: truth source is qagents.l5_vag.statistical."""
import importlib
_src = importlib.import_module("qagents.l5_vag.statistical")
def __getattr__(name):
    return getattr(_src, name)

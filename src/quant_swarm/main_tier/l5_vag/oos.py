"""Compatibility shim: truth source is qagents.l5_vag.oos."""
import importlib
_src = importlib.import_module("qagents.l5_vag.oos")
def __getattr__(name):
    return getattr(_src, name)

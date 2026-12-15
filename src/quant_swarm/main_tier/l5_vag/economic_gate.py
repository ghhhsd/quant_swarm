"""Compatibility shim: truth source is qagents.l5_vag.economic_gate."""
import importlib
_src = importlib.import_module("qagents.l5_vag.economic_gate")
def __getattr__(name):
    return getattr(_src, name)

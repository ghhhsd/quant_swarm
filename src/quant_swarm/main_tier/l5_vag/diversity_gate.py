"""Compatibility shim: truth source is qagents.l5_vag.diversity_gate."""
import importlib
_src = importlib.import_module("qagents.l5_vag.diversity_gate")
def __getattr__(name):
    return getattr(_src, name)

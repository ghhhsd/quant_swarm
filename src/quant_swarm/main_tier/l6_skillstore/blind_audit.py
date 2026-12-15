"""Compatibility shim: truth source is qagents.l6_skillstore.blind_audit."""
import importlib
_src = importlib.import_module("qagents.l6_skillstore.blind_audit")
def __getattr__(name):
    return getattr(_src, name)

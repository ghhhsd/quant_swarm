"""Compatibility shim: truth source is qagents.l6_skillstore.state_machine."""
import importlib
_src = importlib.import_module("qagents.l6_skillstore.state_machine")
def __getattr__(name):
    return getattr(_src, name)

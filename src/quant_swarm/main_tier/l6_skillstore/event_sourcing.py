"""Compatibility shim: truth source is qagents.l6_skillstore.event_sourcing."""
import importlib
_src = importlib.import_module("qagents.l6_skillstore.event_sourcing")
def __getattr__(name):
    return getattr(_src, name)

"""Compatibility shim: truth source is qagents.l6_skillstore.content_hash."""
import importlib
_src = importlib.import_module("qagents.l6_skillstore.content_hash")
def __getattr__(name):
    return getattr(_src, name)

"""Compatibility shim: truth source is qagents.l6_skillstore.skill_store."""
import importlib
_src = importlib.import_module("qagents.l6_skillstore.skill_store")
def __getattr__(name):
    return getattr(_src, name)

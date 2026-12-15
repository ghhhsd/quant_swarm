"""Compatibility shim: truth source is qagents.skill.registry."""
import importlib
_src = importlib.import_module("qagents.skill.registry")
def __getattr__(name):
    return getattr(_src, name)

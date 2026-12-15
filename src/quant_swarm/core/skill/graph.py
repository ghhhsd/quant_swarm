"""Compatibility shim: truth source is qagents.skill.graph."""
import importlib
_src = importlib.import_module("qagents.skill.graph")
def __getattr__(name):
    return getattr(_src, name)

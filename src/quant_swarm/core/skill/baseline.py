"""Compatibility shim: truth source is qagents.skill.baseline."""
import importlib
_src = importlib.import_module("qagents.skill.baseline")
def __getattr__(name):
    return getattr(_src, name)

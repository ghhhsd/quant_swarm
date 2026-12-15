"""Compatibility shim: truth source is qagents.skill.spec."""
import importlib
_src = importlib.import_module("qagents.skill.spec")
def __getattr__(name):
    return getattr(_src, name)

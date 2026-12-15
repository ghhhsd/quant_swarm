"""Compatibility shim: truth source is qagents.skill.parser."""
import importlib
_src = importlib.import_module("qagents.skill.parser")
def __getattr__(name):
    return getattr(_src, name)

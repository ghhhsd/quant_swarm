"""Compatibility shim: truth source is qagents.skill.validator."""
import importlib
_src = importlib.import_module("qagents.skill.validator")
def __getattr__(name):
    return getattr(_src, name)

"""Compatibility shim: truth source is qagents.skill.loader."""
import importlib
_src = importlib.import_module("qagents.skill.loader")
def __getattr__(name):
    return getattr(_src, name)

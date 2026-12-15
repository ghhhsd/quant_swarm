"""Compatibility shim: truth source is qagents.skill.schema."""
import importlib
_src = importlib.import_module("qagents.skill.schema")
def __getattr__(name):
    return getattr(_src, name)

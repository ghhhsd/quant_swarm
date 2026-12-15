"""Compatibility shim: truth source is qagents.skill.executor."""
import importlib
_src = importlib.import_module("qagents.skill.executor")
def __getattr__(name):
    return getattr(_src, name)

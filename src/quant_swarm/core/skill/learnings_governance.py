"""Compatibility shim: truth source is qagents.skill.learnings_governance."""
import importlib
_src = importlib.import_module("qagents.skill.learnings_governance")
def __getattr__(name):
    return getattr(_src, name)

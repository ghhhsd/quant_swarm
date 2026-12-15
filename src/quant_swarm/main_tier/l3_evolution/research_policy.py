"""Compatibility shim: truth source is qagents.l3_evolution.research_policy."""
import importlib
_src = importlib.import_module("qagents.l3_evolution.research_policy")
def __getattr__(name):
    return getattr(_src, name)

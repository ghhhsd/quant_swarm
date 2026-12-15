"""Compatibility shim: truth source is qagents.skill.contract_guard."""
import importlib
_src = importlib.import_module("qagents.skill.contract_guard")
def __getattr__(name):
    return getattr(_src, name)

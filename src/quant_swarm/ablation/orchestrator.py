"""Compatibility shim: truth source is qagents.ablation.orchestrator."""
import importlib
_src = importlib.import_module("qagents.ablation.orchestrator")
def __getattr__(name):
    return getattr(_src, name)

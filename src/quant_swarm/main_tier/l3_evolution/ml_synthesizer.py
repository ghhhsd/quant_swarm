"""Compatibility shim: truth source is qagents.l3_evolution.ml_synthesizer."""
import importlib
_src = importlib.import_module("qagents.l3_evolution.ml_synthesizer")
def __getattr__(name):
    return getattr(_src, name)

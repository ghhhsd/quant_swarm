"""Compatibility shim: truth source is qledger.intake.budget."""
import importlib
_src = importlib.import_module("qledger.intake.budget")
def __getattr__(name):
    return getattr(_src, name)

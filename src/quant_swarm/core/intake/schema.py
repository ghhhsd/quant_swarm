"""Compatibility shim: truth source is qledger.intake.schema."""
import importlib
_src = importlib.import_module("qledger.intake.schema")
def __getattr__(name):
    return getattr(_src, name)

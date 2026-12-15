"""Compatibility shim: truth source is qledger.intake.narrative_intake."""
import importlib
_src = importlib.import_module("qledger.intake.narrative_intake")
def __getattr__(name):
    return getattr(_src, name)

"""Compatibility shim: truth source is qledger.context.assembler."""
import importlib
_src = importlib.import_module("qledger.context.assembler")
def __getattr__(name):
    return getattr(_src, name)

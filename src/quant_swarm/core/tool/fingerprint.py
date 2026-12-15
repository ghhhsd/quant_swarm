"""Compatibility shim: truth source is qagents.tool.fingerprint."""
import importlib
_src = importlib.import_module("qagents.tool.fingerprint")
def __getattr__(name):
    return getattr(_src, name)

"""Compatibility shim: truth source is qcommon.role_taxonomy."""
import importlib
_src = importlib.import_module("qcommon.role_taxonomy")
__all__ = _src.__all__
def __getattr__(name):
    return getattr(_src, name)
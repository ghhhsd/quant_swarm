"""Compatibility shim: truth source is qagents.l5_vag.proxy_screener."""
import importlib
_src = importlib.import_module("qagents.l5_vag.proxy_screener")
def __getattr__(name):
    return getattr(_src, name)

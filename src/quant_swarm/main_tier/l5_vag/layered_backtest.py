"""Compatibility shim: truth source is qagents.l5_vag.layered_backtest."""
import importlib
_src = importlib.import_module("qagents.l5_vag.layered_backtest")
def __getattr__(name):
    return getattr(_src, name)

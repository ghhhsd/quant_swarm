"""Compatibility shim: truth source is qllm.defensive_parser."""
import importlib
_src = importlib.import_module("qllm.defensive_parser")
def __getattr__(name):
    return getattr(_src, name)
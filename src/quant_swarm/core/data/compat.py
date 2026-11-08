"""
兼容旧接口（re-export）。
"""
from core.data.contract import (
    DATA_CONTRACT, get_field_types, DEFAULT_DATA_CONTRACT,
)
from core.data.synthetic import generate_synthetic_data

__all__ = [
    "DATA_CONTRACT", "get_field_types", "DEFAULT_DATA_CONTRACT",
    "generate_synthetic_data",
]
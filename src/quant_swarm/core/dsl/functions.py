"""
函数签名（白名单 + 类型签名 + 特征扩展）。

关键设计：
1. 每个函数显式声明：参数类型、返回类型。
2. 特征名可像字段一样被引用（v3.5 扩展）。
3. 新增函数时必须同时更新签名表 + AST 白名单。
"""
from dataclasses import dataclass
from typing import Dict, Tuple, Set


@dataclass(frozen=True)
class FunctionSignature:
    name: str
    param_types: Tuple[str, ...]
    return_type: str
    variadic: bool = False
    description: str = ""


FUNCTION_SIGNATURES: Dict[str, FunctionSignature] = {
    "ts_mean": FunctionSignature("ts_mean", ("float64", "int64"), "float64"),
    "ts_std": FunctionSignature("ts_std", ("float64", "int64"), "float64"),
    "ts_sum": FunctionSignature("ts_sum", ("float64", "int64"), "float64"),
    "ts_max": FunctionSignature("ts_max", ("float64", "int64"), "float64"),
    "ts_min": FunctionSignature("ts_min", ("float64", "int64"), "float64"),
    "ts_rank": FunctionSignature("ts_rank", ("float64", "int64"), "float64"),
    "abs": FunctionSignature("abs", ("float64",), "float64"),
    "log": FunctionSignature("log", ("float64",), "float64"),
    "sqrt": FunctionSignature("sqrt", ("float64",), "float64"),
    "sign": FunctionSignature("sign", ("float64",), "float64"),
    "clip": FunctionSignature("clip", ("float64", "float64", "float64"), "float64"),
    "rank": FunctionSignature("rank", ("float64",), "float64"),
    "zscore": FunctionSignature("zscore", ("float64",), "float64"),
}

ALLOWED_FUNCS = set(FUNCTION_SIGNATURES.keys())

ALLOWED_NODES = {
    "Expression", "BinOp", "UnaryOp", "Call", "Name", "Load",
    "Constant", "Add", "Sub", "Mult", "Div", "USub", "UAdd",
    "Compare", "Lt", "Gt", "LtE", "GtE", "Eq", "NotEq",
    "BoolOp", "And", "Or", "IfExp",
}

BINOP_TYPE_RULES = {
    "Add": {("float64", "float64"): "float64",
            ("float64", "int64"): "float64",
            ("int64", "float64"): "float64",
            ("int64", "int64"): "int64"},
    "Sub": {("float64", "float64"): "float64",
            ("float64", "int64"): "float64",
            ("int64", "float64"): "float64",
            ("int64", "int64"): "int64"},
    "Mult": {("float64", "float64"): "float64",
             ("float64", "int64"): "float64",
             ("int64", "float64"): "float64",
             ("int64", "int64"): "int64"},
    "Div": {("float64", "float64"): "float64",
            ("float64", "int64"): "float64",
            ("int64", "float64"): "float64",
            ("int64", "int64"): "float64"},
}

COMPARE_TYPE_RULES = {
    "Lt": {("float64", "float64"): "bool"},
    "Gt": {("float64", "float64"): "bool"},
    "LtE": {("float64", "float64"): "bool"},
    "GtE": {("float64", "float64"): "bool"},
    "Eq": {("float64", "float64"): "bool"},
    "NotEq": {("float64", "float64"): "bool"},
}

# =============================================================================
# 原始字段（来自数据契约）
# =============================================================================

from quant_swarm.core.data import DATA_CONTRACT

ALLOWED_FIELDS = set(DATA_CONTRACT.keys())

# =============================================================================
# v3.5：特征名可像字段一样被引用
# =============================================================================

try:
    from quant_swarm.core.features import FEATURE_NAMES

    EXTENDED_ALLOWED_FIELDS = ALLOWED_FIELDS | FEATURE_NAMES
except ImportError:
    EXTENDED_ALLOWED_FIELDS = ALLOWED_FIELDS

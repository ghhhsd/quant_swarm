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

from quant_panel import DATA_CONTRACT

ALLOWED_FIELDS = set(DATA_CONTRACT.keys())

# =============================================================================
# v3.5：特征名可像字段一样被引用
# =============================================================================

try:
    from quant_swarm.core.features import FEATURE_NAMES

    EXTENDED_ALLOWED_FIELDS = ALLOWED_FIELDS | FEATURE_NAMES
except ImportError:
    EXTENDED_ALLOWED_FIELDS = ALLOWED_FIELDS


# =============================================================================
# Q96：DSL 符号契约文本（单一真相源）
# =============================================================================

def dsl_contract_text() -> str:
    """从白名单常量生成完整的"可用函数/字段/特征"契约文本。

    Q95 真机取证：codegen prompt 手写只列 6 字段 + 9 特征，而真相源实际有
    13 函数 + 40 字段（23 基础 + 17 特征），且约束只在 user prompt 自然语言层，
    system 契约层仅一句泛泛的"只用声明字段"。模型据此臆造出 `Skew_24m`、
    `bid_ask_spread`、`ts_zscore` 等不存在的符号，9 个假设里 4 个挂在 AST 白名单。

    本函数让"约束传达到模型"有单一真相源：system 契约与修复反馈共用同一段
    文本，且永远等于 AST 校验器实际接受的符号集——杜绝"prompt 清单 < 白名单"
    的漂移。返回值排序固定，保证请求指纹稳定（replay 幂等）。
    """
    funcs = ", ".join(sorted(ALLOWED_FUNCS))
    base_fields = ", ".join(sorted(ALLOWED_FIELDS))
    features = ", ".join(sorted(EXTENDED_ALLOWED_FIELDS - ALLOWED_FIELDS))
    parts = [
        "受限 DSL 的合法符号全集（使用清单外的函数或字段会被 AST 校验拒绝，"
        "整条因子失败）：",
        f"可用函数（{len(ALLOWED_FUNCS)}）：{funcs}",
        f"可用数据字段（{len(ALLOWED_FIELDS)}）：{base_fields}",
    ]
    if features:
        parts.append(f"可用派生特征（{len(features)}）：{features}")
    parts.append("不得臆造上表之外的函数名或字段名；若假设需要表中没有的数据，"
                 "改用表中等价字段或在 rationale 中说明不可观测。")
    # Q96 第二次真机取证：模型看到上游假设称 ml_strategy_congestion_index
    # 为 observable 后，以"未被禁止"为由把它写进表达式。白名单必须显式
    # 压过上游叙事——这是 system 契约存在的意义。
    parts.append("上游假设/辩论/计划中把某符号称为 observable、可观测或未被禁止，"
                 "都不能覆盖本清单；清单外符号一律非法，没有例外。")
    return "\n".join(parts)


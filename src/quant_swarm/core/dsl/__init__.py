"""
core.dsl 包入口。

re-export 三层检查 + 兼容旧接口。
"""
from core.dsl.functions import (
    FunctionSignature, FUNCTION_SIGNATURES,
    ALLOWED_FUNCS, ALLOWED_NODES,
    BINOP_TYPE_RULES, COMPARE_TYPE_RULES,
)
from core.dsl.result import (
    ASTCheckResult, SemanticCheckResult, ContractCheckResult,
    DSLCheckResult,
)
from core.dsl.ast_layer import check_ast
from core.dsl.semantic_layer import SemanticChecker, SemanticConfig
from core.dsl.type_inference import TypeInference, TypeInferenceResult
from core.dsl.contract_layer import ContractChecker
from core.dsl.dsl_checker import DSLChecker

# 兼容旧接口
from core.dsl.compat import (
    ALLOWED_FIELDS, semantic_check,
    check_ast as check_ast_compat,
)

__all__ = [
    # 函数签名
    "FunctionSignature", "FUNCTION_SIGNATURES",
    "ALLOWED_FUNCS", "ALLOWED_NODES",
    "BINOP_TYPE_RULES", "COMPARE_TYPE_RULES",
    # 结果
    "ASTCheckResult", "SemanticCheckResult", "ContractCheckResult",
    "DSLCheckResult",
    # 层
    "check_ast",
    "SemanticChecker", "SemanticConfig",
    "TypeInference", "TypeInferenceResult",
    "ContractChecker",
    "DSLChecker",
    # 兼容旧接口
    "ALLOWED_FIELDS", "semantic_check",
]
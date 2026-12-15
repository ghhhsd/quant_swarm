"""
core.dsl 包入口。

re-export 三层检查 + 兼容旧接口。
"""
from qkernel.dsl.functions import (
    FunctionSignature, FUNCTION_SIGNATURES,
    ALLOWED_FUNCS, ALLOWED_NODES,
    BINOP_TYPE_RULES, COMPARE_TYPE_RULES,
    dsl_contract_text,
)
from qkernel.dsl.result import (
    ASTCheckResult, SemanticCheckResult, ContractCheckResult,
    DSLCheckResult,
)
from qkernel.dsl.ast_layer import check_ast
from qkernel.dsl.semantic_layer import SemanticChecker, SemanticConfig
from qkernel.dsl.type_inference import TypeInference, TypeInferenceResult
from qkernel.dsl.contract_layer import ContractChecker
from qkernel.dsl.dsl_checker import DSLChecker

# 兼容旧接口
from qkernel.dsl.compat import (
    ALLOWED_FIELDS, semantic_check,
    check_ast as check_ast_compat,
)

__all__ = [
    # 函数签名
    "FunctionSignature", "FUNCTION_SIGNATURES",
    "ALLOWED_FUNCS", "ALLOWED_NODES",
    "BINOP_TYPE_RULES", "COMPARE_TYPE_RULES",
    "dsl_contract_text",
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
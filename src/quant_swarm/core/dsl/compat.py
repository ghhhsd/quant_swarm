"""
兼容旧接口（re-export）。

保留旧的 ALLOWED_NODES / ALLOWED_FUNCS / check_ast / semantic_check 接口。
"""
from quant_swarm.core.dsl.functions import ALLOWED_NODES, ALLOWED_FUNCS
from quant_swarm.core.dsl.ast_layer import check_ast as _check_ast_new
from quant_swarm.core.dsl.semantic_layer import SemanticChecker, SemanticConfig
from quant_swarm.core.data import DATA_CONTRACT

ALLOWED_FIELDS = set(DATA_CONTRACT.keys())


def check_ast(code: str):
    """兼容旧接口：AST 检查。"""
    return _check_ast_new(code, ALLOWED_FIELDS)


def semantic_check(code: str, max_depth: int = 12,
                   max_intermediate: float = 5e8):
    """兼容旧接口：语义检查。"""
    checker = SemanticChecker(SemanticConfig(
        max_nesting_depth=max_depth,
        max_intermediate=max_intermediate,
    ))
    return checker.check(code)


__all__ = [
    "ALLOWED_NODES", "ALLOWED_FUNCS", "ALLOWED_FIELDS",
    "check_ast", "semantic_check",
    "SemanticChecker", "SemanticConfig",
]
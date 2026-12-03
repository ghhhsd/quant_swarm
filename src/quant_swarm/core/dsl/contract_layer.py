"""
契约对齐（第 3 层：数据契约层）。

关键设计：
1. 检查字段是否在契约中。
2. 检查类型是否支持所用操作（通过类型推导）。
3. 失败归为 DATA（数据错误）。
4. 不拦语法错误（AST 层职责）。
5. 不拦计算爆炸（语义层职责）。
"""
from typing import Dict, Set

from quant_swarm.core.dsl.result import ContractCheckResult
from quant_swarm.core.dsl.type_inference import TypeInference


class ContractChecker:
    """契约对齐检查器。"""

    def __init__(self, field_types: Dict[str, str]):
        self.field_types = field_types
        self.inference = TypeInference(field_types)

    def check(self, code: str,
              ast_used_fields: Set[str] = None) -> ContractCheckResult:
        inference_result = self.inference.infer(code)
        if not inference_result.ok:
            return ContractCheckResult(
                False, reason=inference_result.reason,
                field_types=dict(self.field_types),
            )
        if ast_used_fields:
            missing = ast_used_fields - set(self.field_types.keys())
            if missing:
                return ContractCheckResult(
                    False,
                    reason=f"AST 识别的字段不在契约中: {missing}",
                    field_types=dict(self.field_types),
                )
        return ContractCheckResult(
            True, inferred_type=inference_result.inferred_type,
            field_types=dict(self.field_types),
        )
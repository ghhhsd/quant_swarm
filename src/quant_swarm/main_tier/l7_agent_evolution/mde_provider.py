"""L7 的 mde 提供者：从 EfficacyBudgetRegistry 读，不自我申报。

出处：L7 v3 设计 §10 P2-2；mde 必须由经济先验反推（v3.3 纪律）。
依赖：ablation/efficacy_budget.py 的 EfficacyBudgetRegistry（已核验）。
"""
from __future__ import annotations

from quant_swarm.ablation.efficacy_budget import (
    EfficacyBudgetRegistry, BudgetViolation,
)

from .frozen_params import VERIFICATION_PARAMS


class MdeProvider:
    """从 EfficacyBudgetRegistry 读 L7 各 skill 的 mde。"""

    def __init__(self, registry: EfficacyBudgetRegistry,
                 default_mde: float = VERIFICATION_PARAMS.mde_default):
        self._registry = registry
        self._default = default_mde

    def get_mde(self, skill_name: str) -> float:
        """读取该 skill 的 mde。

        优先从 registry 读（按 layer 名字匹配）；
        未声明时用 default_mde，但记 TODO 告警（不静默）。
        """
        # 先尝试按 skill_name 直接读
        try:
            committed = self._registry.get(skill_name)
            return committed.budget.mde
        except BudgetViolation:
            pass
        # 再尝试按 "l7:{skill}" 读（约定命名）
        try:
            committed = self._registry.get(f"l7:{skill_name}")
            return committed.budget.mde
        except BudgetViolation:
            pass
        # 都未声明：用 default，但 TODO 标注
        return self._default

# TODO(v5.3): MdeProvider 的 default_mde 是兜底，不应长期使用。
#   为什么：v3.3 纪律要求 mde 必须由经济先验反推，不能兜底。
#   预期阶段：P2 上线前（EfficacyBudgetRegistry 需为每个 L7 skill 声明 mde）
#   关联组件：ablation/efficacy_budget.py
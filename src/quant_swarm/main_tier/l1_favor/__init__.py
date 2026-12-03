"""L1 FaVOR 逻辑校验层（拆为叙事门 + 因子门）。

v5.5 修正：原先在包初始化时急切导入 FavorLayer / FactorGate，而它们
反向依赖 l2_agents.base_agent，base_agent 又依赖 L0 → l1_favor.failure，
形成 `from main_tier.l1_favor.failure import FailureType` 触发的循环导入。
现用 PEP 562 模块级 __getattr__ 懒加载重量级门对象，轻量的叙事/失败
类型仍急切导出。
"""
from typing import Any

from quant_swarm.main_tier.l1_favor.narrative import (
    Narrative, NarrativeCommitment, NarrativeCommitter,
    Direction, DecayPattern,
)
from quant_swarm.main_tier.l1_favor.narrative_gate import (
    NarrativeGate, NarrativeGateResult,
)
from quant_swarm.main_tier.l1_favor.failure import (
    FailureType, FailureTrace, HEAL_STRATEGY, RETRYABLE,
)
from quant_swarm.main_tier.l1_favor.consistency import (
    NarrativeConsistencyChecker, ConsistencyResult,
)
from quant_swarm.main_tier.l1_favor.facts import FactChecker, FactCheckResult

_LAZY = {
    "Narrator": ("quant_swarm.main_tier.l1_favor.narrator", "Narrator"),
    "NarrationResult": ("quant_swarm.main_tier.l1_favor.narrator", "NarrationResult"),
    "FavorLayer": ("quant_swarm.main_tier.l1_favor.favor", "FavorLayer"),
    "FactorGate": ("quant_swarm.main_tier.l1_favor.factor_gate", "FactorGate"),
    "FavorResult": ("quant_swarm.main_tier.l1_favor.factor_gate", "FavorResult"),
}


def __getattr__(name: str) -> Any:
    if name in _LAZY:
        import importlib
        module_name, attr = _LAZY[name]
        value = getattr(importlib.import_module(module_name), attr)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    # 门（新）
    "NarrativeGate", "NarrativeGateResult",
    "FactorGate",
    # 兼容层
    "FavorLayer", "FavorResult",
    # 叙事
    "Narrative", "NarrativeCommitment", "NarrativeCommitter",
    "Direction", "DecayPattern",
    "Narrator", "NarrationResult",
    # 失败
    "FailureType", "FailureTrace", "HEAL_STRATEGY", "RETRYABLE",
    # 一致性
    "NarrativeConsistencyChecker", "ConsistencyResult",
    # 事实
    "FactChecker", "FactCheckResult",
]

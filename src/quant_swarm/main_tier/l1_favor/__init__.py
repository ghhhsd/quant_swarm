"""L1 FaVOR 逻辑校验层（拆为叙事门 + 因子门）。"""
from main_tier.l1_favor.favor import FavorLayer
from main_tier.l1_favor.narrative_gate import (
    NarrativeGate, NarrativeGateResult,
)
from main_tier.l1_favor.factor_gate import FactorGate, FavorResult
from main_tier.l1_favor.narrative import (
    Narrative, NarrativeCommitment, NarrativeCommitter,
    Direction, DecayPattern,
)
from main_tier.l1_favor.failure import (
    FailureType, FailureTrace, HEAL_STRATEGY, RETRYABLE,
)
from main_tier.l1_favor.consistency import (
    NarrativeConsistencyChecker, ConsistencyResult,
)
from main_tier.l1_favor.facts import FactChecker, FactCheckResult

__all__ = [
    # 门（新）
    "NarrativeGate", "NarrativeGateResult",
    "FactorGate",
    # 兼容层
    "FavorLayer", "FavorResult",
    # 叙事
    "Narrative", "NarrativeCommitment", "NarrativeCommitter",
    "Direction", "DecayPattern",
    # 失败
    "FailureType", "FailureTrace", "HEAL_STRATEGY", "RETRYABLE",
    # 一致性
    "NarrativeConsistencyChecker", "ConsistencyResult",
    # 事实
    "FactChecker", "FactCheckResult",
]
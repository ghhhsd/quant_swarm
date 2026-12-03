"""ResearchPolicy 兼容入口（v5.7 收敛）。

权威实现已迁到 core.research.research_policy；本模块只做 re-export，
避免两套打分逻辑漂移。旧调用 compute(pool=elite_pool, ...) 由 core 版的
pool 兼容参数承接。
"""
from quant_swarm.core.research.research_policy import (
    FamilyScore, PolicyWeights, ResearchPolicy, ResearchPolicyResult,
)

__all__ = [
    "ResearchPolicy", "PolicyWeights", "FamilyScore", "ResearchPolicyResult",
]

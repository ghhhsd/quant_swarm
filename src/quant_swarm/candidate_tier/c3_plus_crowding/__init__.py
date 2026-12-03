"""C3+ 持仓拥挤度约束（shadow mode）。"""
from quant_swarm.candidate_tier.c3_plus_crowding.positions import (
    PositionMatrix, PositionExtractor,
)
from quant_swarm.candidate_tier.c3_plus_crowding.internal_overlap import (
    InternalOverlapChecker, InternalOverlapReport, OverlapPair,
)
from quant_swarm.candidate_tier.c3_plus_crowding.external_proxy import (
    ExternalProxyExtractor, ExternalProxyReport,
)
from quant_swarm.candidate_tier.c3_plus_crowding.crowding_gate import (
    CrowdingGate, CrowdingDecision,
)

__all__ = [
    "PositionMatrix", "PositionExtractor",
    "InternalOverlapChecker", "InternalOverlapReport", "OverlapPair",
    "ExternalProxyExtractor", "ExternalProxyReport",
    "CrowdingGate", "CrowdingDecision",
]
"""L5 预提交门控 VaG。"""
from quant_swarm.main_tier.l5_vag.gate import VaGGate
from quant_swarm.main_tier.l5_vag.result import (
    GateDecision, StatisticalResult, MarginalResult, ConsistencyResult,
)
from quant_swarm.main_tier.l5_vag.oos import (
    walk_forward_split, rolling_oos_sharpes, OOSWindow,
)
from quant_swarm.main_tier.l5_vag.statistical import StatisticalChecker
from quant_swarm.main_tier.l5_vag.marginal import MarginalGainChecker
from quant_swarm.main_tier.l5_vag.consistency import NarrativeConsistencyChecker

__all__ = [
    "VaGGate",
    "GateDecision", "StatisticalResult", "MarginalResult", "ConsistencyResult",
    "walk_forward_split", "rolling_oos_sharpes", "OOSWindow",
    "StatisticalChecker", "MarginalGainChecker",
    "NarrativeConsistencyChecker",
]
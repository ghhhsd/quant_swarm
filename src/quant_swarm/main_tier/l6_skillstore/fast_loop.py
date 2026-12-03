"""
快环：候选池扩充。
"""
from dataclasses import dataclass, field
from typing import List, Optional

from quant_swarm.main_tier.l6_skillstore.skill_store import SkillStore
from quant_swarm.main_tier.l3_evolution import Factor
from quant_swarm.main_tier.l5_vag import GateDecision
from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord


@dataclass
class FastLoopResult:
    round_idx: int
    n_candidates: int
    n_admitted: int
    drafted_fids: List[str] = field(default_factory=list)


class FastLoop:
    """快环：L1→L5→候选池。"""

    def __init__(self, store: SkillStore):
        self.store = store
        self.round_idx = 0

    def run_round(self,
                  admitted_factors: List[Factor],
                  gate_decisions: List[GateDecision],
                  llm_calls_per_factor: dict,
                  gate_params: dict) -> FastLoopResult:
        self.round_idx += 1
        drafted = []
        for factor, decision in zip(admitted_factors, gate_decisions):
            if not decision.admitted:
                continue
            calls = llm_calls_per_factor.get(factor.fid, [])
            self.store.draft(
                fid=factor.fid,
                code=factor.code,
                gate_params=gate_params,
                llm_calls=calls,
            )
            drafted.append(factor.fid)
        return FastLoopResult(
            round_idx=self.round_idx,
            n_candidates=len(admitted_factors),
            n_admitted=len(drafted),
            drafted_fids=drafted,
        )
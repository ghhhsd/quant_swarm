"""
L2 编排：analysts → debate → codegen。
"""
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional

from main_tier.l2_agents.llm_client import LLMClient, LLMCallRecord
from main_tier.l2_agents.analyst import AnalystAgent, AnalystReport
from main_tier.l2_agents.debate import DebateAgent, DebateSession, DebateSummary
from main_tier.l2_agents.codegen import CodegenAgent, CodegenReport
from main_tier.l2_agents.base_agent import AgentFailure
from main_tier.l1_favor.favor import FavorResult
from main_tier.l0_governance import GovernanceLayer


@dataclass
class NetworkResult:
    """L2 完整输出。"""
    hid: str
    analysts: List[AnalystReport]
    debate: DebateSummary
    codegen: CodegenReport
    all_llm_hashes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hid": self.hid,
            "analysts": [a.to_dict() for a in self.analysts],
            "debate": self.debate.to_dict(),
            "codegen": self.codegen.to_dict(),
            "all_llm_hashes": self.all_llm_hashes,
        }


class MultiAgentNetwork:
    """多 Agent 协作网络。"""

    def __init__(self,
                 governance: GovernanceLayer,
                 analyst_llm: LLMClient,
                 debate_llm: LLMClient,
                 codegen_llm: LLMClient,
                 max_debate_rounds: int = 3,
                 convergence_threshold: float = 0.15):
        self.gov = governance
        self.analyst_llm = analyst_llm
        self.debate_llm = debate_llm
        self.codegen_llm = codegen_llm
        self.max_debate_rounds = max_debate_rounds
        self.convergence_threshold = convergence_threshold
        self.all_calls: List[LLMCallRecord] = []

        if codegen_llm is analyst_llm:
            print("[WARN] codegen 与 analyst 共用同一 LLMClient 实例，"
                  "存在同源自证风险")

    def run(self, favor: FavorResult) -> NetworkResult:
        if not favor.passed:
            raise AgentFailure(
                favor.failure_type or "logic",
                f"L1 未通过：{favor.failure_trace.message if favor.failure_trace else ''}",
            )
        narrative = favor.narrative
        self._reset_agents()

        tech = AnalystAgent(self.analyst_llm, self.gov, "technical")
        fund = AnalystAgent(self.analyst_llm, self.gov, "fundamental")
        analysts = [tech.run(narrative), fund.run(narrative)]

        bull = DebateAgent(self.debate_llm, self.gov, "bull")
        bear = DebateAgent(self.debate_llm, self.gov, "bear")
        session = DebateSession(
            bull, bear, self.max_debate_rounds, self.convergence_threshold)
        debate = session.run(narrative)

        codegen = CodegenAgent(self.codegen_llm, self.gov)
        report = codegen.run(favor, debate)

        self.all_calls = (
            tech.calls + fund.calls + bull.calls + bear.calls + codegen.calls
        )
        all_hashes = [c.content_hash() for c in self.all_calls]

        return NetworkResult(
            hid=narrative.hid,
            analysts=analysts,
            debate=debate,
            codegen=report,
            all_llm_hashes=all_hashes,
        )

    def _reset_agents(self) -> None:
        self.all_calls.clear()
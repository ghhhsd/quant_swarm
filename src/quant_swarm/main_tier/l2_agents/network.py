"""
L2 编排：analysts → debate → codegen。

关键变更：
- 旧接口：`run(favor: FavorResult)` —— 依赖 L1 的"通过状态"
- 新接口：`run(narrative, commitment)` —— 只依赖叙事 + 承诺

这样 L2 不依赖 L1 的"通过状态"，依赖方向单向。
"""
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional

from main_tier.l2_agents.llm_client import LLMClient, LLMCallRecord
from main_tier.l2_agents.analyst import AnalystAgent, AnalystReport
from main_tier.l2_agents.debate import (
    DebateAgent, DebateSession, DebateSummary,
)
from main_tier.l2_agents.codegen import CodegenAgent, CodegenReport
from main_tier.l2_agents.base_agent import AgentFailure
from main_tier.l1_favor.narrative import Narrative, NarrativeCommitment
from main_tier.l1_favor.failure import FailureType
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

    def run(self,
            narrative: Narrative,
            narrative_commitment: NarrativeCommitment) -> NetworkResult:
        """
        L2 编排。

        前置条件：
        - narrative 由 NarrativeGate 产出
        - narrative_commitment 由 NarrativeGate 产出

        注意：不再接收 FavorResult，只接收叙事 + 承诺。
        """
        if narrative_commitment is None:
            raise AgentFailure(
                FailureType.LOGIC,
                "叙事未预承诺：L2 拒绝处理未哈希锁定的假设",
            )
        if narrative_commitment.narrative.hid != narrative.hid:
            raise AgentFailure(
                FailureType.LOGIC,
                f"commitment.hid ({narrative_commitment.narrative.hid}) "
                f"!= narrative.hid ({narrative.hid})",
            )

        self._reset_agents()

        # 1) 分析师
        tech = AnalystAgent(self.analyst_llm, self.gov, "technical")
        fund = AnalystAgent(self.analyst_llm, self.gov, "fundamental")
        analysts = [tech.run(narrative), fund.run(narrative)]

        # 2) 多空辩论
        bull = DebateAgent(self.debate_llm, self.gov, "bull")
        bear = DebateAgent(self.debate_llm, self.gov, "bear")
        session = DebateSession(
            bull, bear, self.max_debate_rounds, self.convergence_threshold)
        debate = session.run(narrative)

        # 3) 编码
        codegen = CodegenAgent(self.codegen_llm, self.gov)
        report = codegen.run(narrative, narrative_commitment, debate)

        # 4) 累积 LLM 调用记录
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
"""
L2 编排：analysts → debate → codegen。

与 v3.1 分层对齐：
- 接收 L1 的 FavorResult（已过逻辑校验 + 叙事预承诺）。
- 输出 CodegenReport，供 L4 沙箱 / L5 门控消费。
- 失败抛 AgentFailure，带 FailureType，由上层路由到 L1 自愈分流。
- 所有 LLM 调用记录累积到 self.all_calls，供 L6 事件溯源。

v3.2 接口变更：
- 旧：run(favor: FavorResult) —— 依赖 L1 的"通过状态"
- 新：run(narrative, commitment) —— 只依赖叙事 + 承诺
"""
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional

from main_tier.l2_agents.llm_client import LLMCallRecord, as_audited_client
from core.llm import AuditedLLMClient
from main_tier.l2_agents.analyst import AnalystAgent, AnalystReport
from main_tier.l2_agents.debate import DebateAgent, DebateSession, DebateSummary
from main_tier.l2_agents.codegen import CodegenAgent, CodegenReport
from main_tier.l2_agents.plan_gate import PlanGate, CodingPlan
from main_tier.l2_agents.base_agent import AgentFailure
from main_tier.l1_favor.narrative import Narrative, NarrativeCommitment
from main_tier.l1_favor.failure import FailureType
from main_tier.l0_governance import GovernanceLayer


@dataclass
class NetworkResult:
    """L2 完整输出（结构化，可序列化进事件流）。"""
    hid: str
    analysts: List[AnalystReport]
    debate: DebateSummary
    codegen: CodegenReport
    plan: Optional[CodingPlan] = None
    all_llm_hashes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hid": self.hid,
            "analysts": [a.to_dict() for a in self.analysts],
            "debate": self.debate.to_dict(),
            "codegen": self.codegen.to_dict(),
            "plan": (self.plan.__dict__ if self.plan else None),
            "all_llm_hashes": self.all_llm_hashes,
        }


class MultiAgentNetwork:
    """
    多 Agent 协作网络。

    异构设计（v5.5：统一 AuditedLLMClient）：
    - 分析师 / 辩手 / 编码员各自可注入不同 AuditedLLMClient 实例。
    - 编码员温度（0.3）显著低于辩手（0.8），分析师居中（0.5）。
    - 若外部传入同一个 client 实例，构造函数会发出警告（同源风险）。
    """

    def __init__(self,
                 governance: GovernanceLayer,
                 analyst_llm: AuditedLLMClient,
                 debate_llm: AuditedLLMClient,
                 codegen_llm: AuditedLLMClient,
                 planner_llm: Optional[AuditedLLMClient] = None,
                 max_debate_rounds: int = 3,
                 convergence_threshold: float = 0.15,
                 enable_plan_gate: bool = True):
        self.gov = governance
        event_log = getattr(governance, "event_log", None)
        # 同源检查在适配之前做（适配会把每个 Stub 包成不同实例）
        if codegen_llm is analyst_llm:
            print("[WARN] codegen 与 analyst 共用同一 LLM 实例，"
                  "存在同源自证风险（v3.1 L1 纪律：弱独立性）")
        # 兼容旧调用方传入 StubLLMClient：统一包装为审计客户端
        analyst_llm = as_audited_client(analyst_llm, event_log)
        debate_llm = as_audited_client(debate_llm, event_log)
        codegen_llm = as_audited_client(codegen_llm, event_log)
        self.analyst_llm = analyst_llm
        self.debate_llm = debate_llm
        self.codegen_llm = codegen_llm
        self.planner_llm = as_audited_client(
            planner_llm or codegen_llm, event_log)
        self.max_debate_rounds = max_debate_rounds
        self.convergence_threshold = convergence_threshold
        self.enable_plan_gate = enable_plan_gate
        self.all_calls: List[LLMCallRecord] = []

    @classmethod
    def from_single_client(cls, governance: GovernanceLayer,
                           llm: AuditedLLMClient, **kwargs):
        """便利构造：所有角色共用一个审计客户端（测试/单 provider 场景）。"""
        return cls(governance, analyst_llm=llm, debate_llm=llm,
                   codegen_llm=llm, **kwargs)

    def run(self,
            narrative: Narrative,
            narrative_commitment: NarrativeCommitment) -> NetworkResult:
        """
        L2 编排。

        前置条件：
        - narrative 由 NarrativeGate 产出
        - narrative_commitment 由 NarrativeGate 产出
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

        # 1) 分析师（技术 + 基本面）
        tech = AnalystAgent(self.analyst_llm, self.gov, "technical")
        fund = AnalystAgent(self.analyst_llm, self.gov, "fundamental")
        analysts = [tech.run(narrative), fund.run(narrative)]

        # 2) 多空辩论
        bull = DebateAgent(self.debate_llm, self.gov, "bull")
        bear = DebateAgent(self.debate_llm, self.gov, "bear")
        session = DebateSession(
            bull, bear, self.max_debate_rounds, self.convergence_threshold)
        debate = session.run(narrative)

        # 3) 计划门（v3.4 前馈控制）
        plan = None
        if self.enable_plan_gate:
            plan_gate = PlanGate(self.planner_llm, self.gov)
            plan = plan_gate.run(narrative, debate)

        # 4) 编码
        codegen = CodegenAgent(self.codegen_llm, self.gov)
        report = codegen.run(narrative, narrative_commitment, debate)

        # 5) 累积所有 LLM 调用记录（供 L6 路 A）
        self.all_calls = (
                tech.calls + fund.calls + bull.calls + bear.calls
                + codegen.calls
        )
        if plan and hasattr(plan_gate, "calls"):
            # plan_gate 的 LLM 调用同样计入血统（旧版此处为 pass，遗漏）
            self.all_calls = self.all_calls + plan_gate.calls

        all_hashes = [c.content_hash() for c in self.all_calls]

        return NetworkResult(
            hid=narrative.hid,
            analysts=analysts,
            debate=debate,
            codegen=report,
            plan=plan,
            all_llm_hashes=all_hashes,
        )

    def _reset_agents(self) -> None:
        self.all_calls.clear()
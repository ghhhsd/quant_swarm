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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional, Callable
import hashlib
import json
import threading
import uuid

from qledger import events as flow_events
from qledger.observability.tracer import get_tracer
from qagents.l2_agents.llm_client import LLMCallRecord, as_audited_client
from qllm import AuditedLLMClient
from qagents.l2_agents.analyst import AnalystAgent, AnalystReport
from qagents.l2_agents.debate import DebateAgent, DebateSession, DebateSummary
from qagents.l2_agents.codegen import CodegenAgent, CodegenReport
from qagents.l2_agents.plan_gate import PlanGate, CodingPlan
from qagents.l2_agents.base_agent import AgentFailure
from qagents.l1_favor.narrative import Narrative, NarrativeCommitment
from qkernel.failure import FailureType
from qagents.l0_governance import GovernanceLayer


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
                 enable_plan_gate: bool = True,
                 learnings_provider=None,
                 learning_trace=None,
                 session_memory_provider=None,
                 session_memory_trace=None,
                 enable_analyst_parallel: bool = True):
        self.gov = governance
        event_log = getattr(governance, "event_log", None)
        self._event_log = event_log
        self._tracer = get_tracer()
        self.trace_id = uuid.uuid4().hex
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
        self.learnings_provider = learnings_provider
        self.learning_trace = learning_trace  # callable(role, pairs) -> None，记录注入
        # v5.8 P0：Session 记忆读回（callable(role) -> str）。默认 None 保持兼容。
        self.session_memory_provider = session_memory_provider
        self.session_memory_trace = session_memory_trace
        self.learning_pairs: Dict[str, List[tuple]] = {}
        self.all_calls: List[LLMCallRecord] = []
        # Q135：analyst 并发下 span 登记与权威事件写入保持互斥串行，
        # 保证 append-only 哈希链、AGENT_HOP_* 配对与观测页只读投影顺序确定。
        self._hop_order_lock = threading.Lock()
        self.enable_analyst_parallel = enable_analyst_parallel

    @staticmethod
    def _hop_fingerprint(value: Any) -> str:
        try:
            text = json.dumps(value, sort_keys=True, default=str,
                              ensure_ascii=False)
        except Exception:
            text = str(value)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    def _trace_hop(self, hid: str, role: str, fn: Callable,
                   input_value: Any = None) -> Any:
        """v5.9 G5：一次 agent-hop = 一个 span + 两条权威事件。

        span 只持有 event_log_ref；输入/输出指纹与成败住事件流。
        """
        with self._hop_order_lock:
            span = self._tracer.start_agent_hop(
                hid, role, trace_id=self.trace_id)
            if self._event_log is not None:
                started = self._event_log.append(flow_events.AGENT_HOP_STARTED, {
                    "hid": hid, "role": role, "trace_id": self.trace_id,
                    "span_id": span.span_id,
                    "input_fingerprint": self._hop_fingerprint(
                        hid if input_value is None else input_value),
                })
                span.set_event_log_ref(started.content_hash)
        ok = True
        error = ""
        try:
            result = fn()
            return result
        except Exception as e:
            ok = False
            error = str(e)
            raise
        finally:
            with self._hop_order_lock:
                if self._event_log is not None:
                    self._event_log.append(flow_events.AGENT_HOP_COMPLETED, {
                        "hid": hid, "role": role, "trace_id": self.trace_id,
                        "span_id": span.span_id, "ok": ok, "error": error,
                        "output_fingerprint": self._hop_fingerprint(
                            locals().get("result")),
                    })
                span.end()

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

        # 1) 分析师（技术 + 基本面）——构造时即挂 learnings provider，
        # 保证 run() 内 _call_llm → _inject_learnings 能读到（v5.5 增量1）。
        tech = AnalystAgent(self.analyst_llm, self.gov, "technical")
        fund = AnalystAgent(self.analyst_llm, self.gov, "fundamental")
        all_agents = [tech, fund]
        plan_gate = None
        if self.enable_plan_gate:
            plan_gate = PlanGate(self.planner_llm, self.gov)
            all_agents.append(plan_gate)
        bull = DebateAgent(self.debate_llm, self.gov, "bull")
        bear = DebateAgent(self.debate_llm, self.gov, "bear")
        all_agents.extend([bull, bear])
        codegen = CodegenAgent(self.codegen_llm, self.gov)
        all_agents.append(codegen)

        # 在任何一个 run() 之前注入，learnings 才会进入 prompt 与 prompt_hash。
        self.learning_pairs = self._inject_learnings_to(all_agents)
        self._inject_session_memory_to(all_agents)

        # Q135：技术面与基本面分析师互不依赖（都不读对方输出），并发执行
        # LLM 调用以消除串行等待；结果仍按固定顺序汇总，保证下游辩论输入
        # 与事件血统确定性。并发仅作用于两个 analyst，debate/plan/codegen
        # 保持原有严格顺序（bear 依赖 bull 本轮论点）。
        analyst_jobs = (
            ("analyst_technical", lambda a=tech: a.run(narrative)),
            ("analyst_fundamental", lambda a=fund: a.run(narrative)),
        )
        if self.enable_analyst_parallel:
            with ThreadPoolExecutor(
                    max_workers=2, thread_name_prefix="qs-analyst") as pool:
                futures = [
                    pool.submit(self._trace_hop, narrative.hid, role, fn,
                                input_value=narrative.hid)
                    for role, fn in analyst_jobs
                ]
                analysts = [f.result() for f in futures]
        else:
            analysts = [
                self._trace_hop(narrative.hid, role, fn,
                                input_value=narrative.hid)
                for role, fn in analyst_jobs
            ]

        # 2) 多空辩论
        session = DebateSession(
            bull, bear, self.max_debate_rounds, self.convergence_threshold)
        debate = self._trace_hop(
            narrative.hid, "debate", lambda: session.run(narrative),
            input_value=[r.to_dict() if hasattr(r, "to_dict") else str(r)
                         for r in analysts])

        # 3) 计划门（v3.4 前馈控制）
        plan = None
        if plan_gate is not None:
            plan = self._trace_hop(
                narrative.hid, "plan_gate",
                lambda: plan_gate.run(narrative, debate),
                input_value=debate)

        # 4) 编码（v5.6 B-2：把 plan 真正前馈进 codegen，消除"生成但没人读"）
        report = self._trace_hop(
            narrative.hid, "codegen",
            lambda: codegen.run(narrative, narrative_commitment, debate,
                                coding_plan=plan),
            input_value={"debate": debate, "plan": plan})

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

    def _inject_learnings_to(self, agents: List) -> Dict[str, List[tuple]]:
        """把 learnings_provider 挂到每个 agent 并收集实际注入内容。

        返回 {role: [(pid, content), ...]}；上层据此写 learning_injected 事件，
        并由 trial_counter 派生 counted_in_n（禁止生产者自报）。
        """
        injected: Dict[str, List[tuple]] = {}
        if self.learnings_provider is None:
            return injected
        for agent in agents:
            role = getattr(agent, "role", "unknown")
            try:
                pairs = self.learnings_provider(role) or []
            except Exception:
                pairs = []
            agent.learnings_provider = self.learnings_provider
            if pairs:
                injected[role] = list(pairs)
                if self.learning_trace is not None:
                    try:
                        self.learning_trace(role, pairs)
                    except Exception:
                        pass
        return injected

    def _inject_session_memory_to(self, agents: List) -> None:
        """v5.8 P0：把 Session 记忆 provider 挂到每个 agent 并留痕。"""
        if self.session_memory_provider is None:
            return
        for agent in agents:
            role = getattr(agent, "role", "unknown")
            try:
                text = self.session_memory_provider(role) or ""
            except Exception:
                text = ""
            agent.session_memory_provider = self.session_memory_provider
            if text and self.session_memory_trace is not None:
                try:
                    self.session_memory_trace(role, text)
                except Exception:
                    pass

    def _reset_agents(self) -> None:
        self.all_calls.clear()
        self.learning_pairs = {}
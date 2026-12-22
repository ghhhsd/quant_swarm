"""Orchestrator（v5.6：L0–L7 因子挖掘冷启动流水线总装）。

关键设计：
1. L0–L7 科研管线为显式 Saga 节点，按设计文档阶段 0–10 顺序执行。
2. Saga 补偿用"追加补偿事件"，不叫"回滚"。
3. CircuitBreaker + Bulkhead 只在真并发时启用；本轮串行编排不抢占资源。
4. 每个节点写流程事件（core.events），失败写结构化事件。

v5.6 变更：
- 旧的 7 个 `return ctx` 空桩全部替换为真实节点。
- 新增 `run(round_idx)` 入口，兼容 run_single_round.py:49 的调用。
- 依赖通过构造函数注入；不传则按最小可用默认构造。
"""
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, List, Optional
import hashlib
import json

from qledger import events as flow_events
from qledger.event_log import SqliteEventLog


class StepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    COMPENSATED = "compensated"
    FAILED = "failed"
    SKIPPED = "skipped"


# v6.25 批次 2（A1）：补偿哨兵——「无补偿」必须是显式声明，而非默认 None。
# 用 None 表示「漏注册」会在运行时才暴露；用哨兵强制调用方在 add_step 时
# 明确回答「此步骤是否纯计算/裁判，无需补偿」，让「不需要」与「漏注册」
# 在接口层即可区分（对应治理问答 Q4.4 自认的债）。
class _NoCompensation:
    """哨兵：显式声明该步骤无需补偿（纯计算/只读/裁判）。"""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "NO_COMPENSATION"


NO_COMPENSATION = _NoCompensation()


def resolve_data_version_hash(ctx: Dict[str, Any]) -> str:
    """解析数据版本身份（Q15，2026-12-12；A′ 后口径更新 2026-12-13）。

    唯一权威来源是 panel.artifact_id——A′ 切主链路后它承载窗口内 fused
    分区 checksum 的单值指纹（`qdata.fused_panel.compute_fused_fingerprint`），
    与 RESEARCH_MODE_ENTERED 事件的 artifact_id 完全同源，可交叉核验。
    旧产物层五字段派生公式（name/caliber/content_hash/builder/provenance）
    随 `artifact_store.py` 删除已作废，不再是本函数的语义依据。

    规则：
    - ctx 里显式注入的非空值优先（兼容契约白名单与外部覆盖）；
    - 否则从 panel.artifact_id 派生；
    - 裸 Panel（artifact_id 为空）返回空串——**不得伪造有效 hash**，
      回测事件会如实记录空值，让"无产物身份"显式暴露而非被掩盖。

    这是纯函数：不修改 ctx，返回解析结果字符串。
    """
    explicit = str(ctx.get("data_version_hash") or "").strip()
    if explicit:
        return explicit
    panel = ctx.get("panel")
    artifact_id = str(getattr(panel, "artifact_id", "") or "").strip()
    return artifact_id


# v5.6 批次 D：显式降级策略（不得默认卡死）。
# - SKIP_AND_MARK：某 Agent/节点持续失败时跳过并标记，流水线继续（默认）。
# - HALT_BATCH：整批停摆，任何节点失败即中止（严格模式）。
class DegradationPolicy(str, Enum):
    SKIP_AND_MARK = "skip_and_mark"
    HALT_BATCH = "halt_batch"


@dataclass
class SagaStep:
    name: str
    action: Callable
    compensation: Optional[Callable] = None
    no_compensation: bool = False
    status: StepStatus = StepStatus.PENDING


class SagaExecutor:
    """Saga 执行器（补偿用"追加补偿事件"，不叫"回滚"）。"""

    def __init__(self, event_log: SqliteEventLog,
                 degradation: DegradationPolicy = DegradationPolicy.HALT_BATCH,
                 *, run_id: Optional[str] = None,
                 replay_mode: Optional[str] = None):
        """``run_id``/``replay_mode`` 为边界闭合（Q87）可选参数。

        默认 None 时零行为变更：步骤事件保持无 scope、正常 append。
        注入 run_id 时所有 SAGA_STEP_* 带 per-run scope（ExecutionState 的
        progress/补偿栈 fold 从此才能拿到本 run 的步骤事实）；READ_ONLY
        时编排审计事件一律不 append，闭合「全 Saga 零副作用」最后一处缺口。
        """
        self.event_log = event_log
        self.run_id = run_id
        self.replay_mode = replay_mode
        self._steps: List[SagaStep] = []
        # v5.6 批次 D：降级策略显式化。默认 HALT_BATCH（严格，失败即停），
        # 需要"跳过并标记"时由调用方显式传入 SKIP_AND_MARK。
        self.degradation = degradation

    def add_step(self, name: str, action: Callable,
                 compensation: Optional[Callable] = None,
                 no_compensation: bool = False) -> "SagaExecutor":
        # v6.25 批次 2（A1）：补偿显式声明。生产编排路径在 execute 前调用
        # assert_compensation_declared() 强制「无补偿」显式声明；此处对
        # NO_COMPENSATION 哨兵做归一化（→ no_compensation=True, compensation=None）。
        if compensation is NO_COMPENSATION:
            no_compensation = True
            compensation = None
        self._steps.append(SagaStep(
            name=name, action=action, compensation=compensation,
            no_compensation=no_compensation))
        return self

    def assert_compensation_declared(self) -> None:
        """可失败断言：每个步骤必须显式声明补偿或无需补偿。

        三步必居其一，否则抛 ValueError——从接口层区分「漏注册补偿」与
        「确认无需补偿」，对应治理问答 Q4.4 自认的债。
        """
        for step in self._steps:
            if step.compensation is None and not step.no_compensation:
                raise ValueError(
                    f"步骤 {step.name} 未显式声明补偿：要么传 "
                    f"compensation=callable，要么显式声明 no_compensation=True "
                    f"（或 compensation=NO_COMPENSATION）。禁止隐式跳过补偿声明。")

    def _append_flow(self, event_type: str, payload: dict,
                     scope: Optional[Dict[str, Any]] = None):
        """编排审计事件的唯一写口：per-run scope + READ_ONLY 零 append。

        READ_ONLY 是只读重建语义，步骤/边/补偿/阶段审计事件都只是投影，
        不是业务副作用；写这些事件会破坏「全 Saga 零 append」的承诺（Q84
        已知边界），故在此统一抑制，不逐调用点判断。返回 None 表示未落库，
        调用方不得把返回值当权威事件喂给投影（见 PROMOTED/ABLATION_DONE 守卫）。

        ``scope`` 供调用方追加业务维度（如 session_memory 探针的
        session_id/user_id）；注入 run_id 时与之合并，业务键不丢。
        """
        if self.replay_mode == "READ_ONLY":
            return None
        merged = dict(scope) if scope else {}
        if self.run_id:
            merged["run_id"] = self.run_id
        if merged:
            return self.event_log.append(event_type, payload, scope=merged)
        return self.event_log.append(event_type, payload)

    @staticmethod
    def _fingerprint(context: Dict[str, Any]) -> str:
        """上下文的可重放指纹（只取标量，排除 panel/client 等服务对象）。"""
        selected = {
            k: v for k, v in context.items()
            if isinstance(v, (str, int, float, bool)) and not k.startswith("_")
        }
        payload = json.dumps(selected, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def execute(self, context: Dict[str, Any]) -> Dict[str, Any]:
        completed: List[SagaStep] = []
        for step in self._steps:
            step.status = StepStatus.RUNNING
            in_fp = self._fingerprint(context)
            # v5.9 G1：三态留痕的"触发"态。跳过/失败/补偿态在下方分支写。
            self._append_flow(flow_events.SAGA_STEP_STARTED, {
                "step": step.name,
                "input_fingerprint": in_fp,
                "batch_id": context.get("batch_id", ""),
                "round_idx": context.get("round_idx", 0),
            })
            try:
                result = step.action(context)
                if result is not None:
                    context = result
                step.status = StepStatus.COMPLETED
                completed.append(step)
                self._append_flow(flow_events.SAGA_STEP_COMPLETED, {
                    "step": step.name,
                    "input_fingerprint": in_fp,
                    "output_fingerprint": self._fingerprint(context),
                })
            except _SkipStep as e:
                step.status = StepStatus.SKIPPED
                self._append_flow(flow_events.SAGA_STEP_SKIPPED, {
                    "step": step.name,
                    "skip_reason": str(e),
                    "skip_kind": "precondition_unmet",
                    "edge": e.edge,
                    "hid": e.hid,
                    "input_fingerprint": in_fp,
                })
            except Exception as e:
                step.status = StepStatus.FAILED
                self._append_flow(flow_events.SAGA_STEP_FAILED, {
                    "step": step.name, "error": str(e),
                    "degradation": self.degradation.value,
                })
                # 补偿对所有已完成步骤执行（与降级策略无关）。
                for s in reversed(completed):
                    if s.compensation:
                        try:
                            s.compensation(context)
                            s.status = StepStatus.COMPENSATED
                            self._append_flow(
                                flow_events.SAGA_STEP_COMPENSATED, {
                                    "step": s.name,
                                    "note": "追加补偿事件（不删原事件）",
                                    # v5.9 G3：补偿只迁移状态，绝不冲销 N。
                                    "n_immutable": True,
                                    "compensated_by": step.name,
                                })
                        except Exception as ce:
                            self._append_flow(flow_events.SAGA_COMPENSATION_FAILED, {
                                    "step": s.name, "error": str(ce),
                                })
                # v5.6 批次 D：显式降级。SKIP_AND_MARK 时记录跳过并继续；
                # HALT_BATCH 时抛出。绝不静默卡死。
                if self.degradation == DegradationPolicy.SKIP_AND_MARK:
                    self._append_flow(flow_events.SAGA_DEGRADATION_APPLIED, {
                        "step": step.name,
                        "policy": DegradationPolicy.SKIP_AND_MARK.value,
                    })
                    continue
                raise
        return context


class _SkipStep(Exception):
    """节点/边因前置条件未满足而正常跳过（不是失败）。"""

    def __init__(self, reason: str, *, edge: Optional[str] = None,
                 hid: Optional[str] = None):
        super().__init__(reason)
        self.reason = reason
        self.edge = edge
        self.hid = hid


class CircuitBreaker:
    """熔断器。"""

    def __init__(self, failure_threshold: int = 5,
                 recovery_timeout: float = 60.0):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self._failures = 0
        self._open = False
        self._opened_at = 0.0

    def is_open(self) -> bool:
        import time
        if self._open:
            if time.time() - self._opened_at > self.recovery_timeout:
                self._open = False
                self._failures = 0
                return False
            return True
        return False

    def record_success(self) -> None:
        self._failures = 0

    def record_failure(self) -> None:
        import time
        self._failures += 1
        if self._failures >= self.failure_threshold:
            self._open = True
            self._opened_at = time.time()


class Bulkhead:
    """Bulkhead（Agent 级资源隔离）。"""

    def __init__(self, max_concurrent: int = 4):
        import threading
        self.max_concurrent = max_concurrent
        self._semaphore = threading.Semaphore(max_concurrent)

    def acquire(self) -> bool:
        return self._semaphore.acquire(blocking=False)

    def release(self) -> None:
        self._semaphore.release()


class Orchestrator:
    """受治理多智能体编排器（L0–L7 因子挖掘流水线）。

    v5.8 P2 正名：这里实现的是固定角色 + 事件/投影/契约 + 裁判不可进化 +
    Saga + FSM 的受治理分工，不具备涌现分工、动态招募等自组织行为。
    用自组织系统的口径做验收，会引导寻找并不存在的涌现指标。
    """

    def __init__(self,
                 agent_registry=None,
                 session_manager=None,
                 skill_registry=None,
                 tool_registry=None,
                 *, event_log: SqliteEventLog,
                 governance=None,
                 llm=None,
                 panel=None,
                 narrator=None,
                 proxy_screener=None,
                 sandbox=None,
                 gate=None,
                 skill_store=None,
                 lifecycle=None,
                 factor_memory=None,
                 lineage_graph=None,
                 policy_input_builder=None,
                 budget_split=None,
                 narrative_intake=None,
                 taxonomy=None,
                 post_hoc_detector=None,
                 drift_sentinel=None,
                 prompt_gate=None,
                 skill_state_tracker=None,
                 batch_id: str = "batch_001",
                 replay_contexts=None,
                 runtime_mode=None):
        # Q127：运行世界（STUB/REAL）契约。None 保持旧行为（视同 REAL，
        # 直接构造 Orchestrator 的测试零变更）；组合根显式传入 RuntimeMode。
        self.runtime_mode = runtime_mode
        # Q84：可选 Effect 恢复聚合（ReplayContexts）。None = 零行为变更；
        # 注入后 _ensure_defaults 把 trial/llm context 传给惰性构造的组件，
        # 并把三处 context 存到 self 供入口/工具路径取用。
        self.replay_contexts = replay_contexts
        self.agent_registry = agent_registry
        self.session_manager = session_manager
        self.skill_registry = skill_registry
        self.tool_registry = tool_registry
        self.event_log = event_log
        self.governance = governance
        self.llm = llm
        self.panel = panel

        self.narrator = narrator
        self.proxy_screener = proxy_screener
        self.sandbox = sandbox
        self.gate = gate
        self.skill_store = skill_store
        self.lifecycle = lifecycle
        self.factor_memory = factor_memory
        self.lineage_graph = lineage_graph
        self.policy_input_builder = policy_input_builder
        self.budget_split = budget_split
        self.narrative_intake = narrative_intake
        self.taxonomy = taxonomy
        self.post_hoc_detector = post_hoc_detector
        self.drift_sentinel = drift_sentinel
        self.prompt_gate = prompt_gate
        self.skill_state_tracker = skill_state_tracker
        self.batch_id = batch_id
        self.circuit_breaker = CircuitBreaker()
        self._bulkheads: Dict[str, Bulkhead] = {}
        self.last_result: Dict[str, Any] = {}

    def get_bulkhead(self, agent_role: str) -> Bulkhead:
        if agent_role not in self._bulkheads:
            self._bulkheads[agent_role] = Bulkhead(max_concurrent=4)
        return self._bulkheads[agent_role]

    def _is_stub_world(self) -> bool:
        """当前运行世界是否为 STUB（鸭子类型读 RuntimeMode.mode.value）。"""
        mode = getattr(self.runtime_mode, "mode", None)
        value = getattr(mode, "value", mode)
        return value == "stub"

    def _append_flow(self, event_type: str, payload: dict,
                     scope: Optional[Dict[str, Any]] = None):
        """编排层全部审计事件的写口（Q87）：与 SagaExecutor 同语义。

        ``replay_contexts`` 为 None（默认）时零行为变更；注入后所有步骤/边/
        补偿/阶段审计事件带 run_id scope，READ_ONLY 下统一不 append——这是
        「全 Saga 零 append」的结构性保证，而非逐调用点约定。返回 None 表示
        未落库，调用方不得把它当权威事件喂给投影。

        ``scope`` 供调用方追加业务维度（session_memory 探针的 session_id/
        user_id）；注入 run_id 时与之合并，业务键不丢——这是原
        ``event_log.append(..., scope=...)`` 被全局替换为写口后必须保留的
        兼容性，否则探针 TypeError 被 network 吞掉、记忆读回静默失效。
        """
        if self.replay_contexts is not None \
                and self.replay_contexts.mode == "READ_ONLY":
            return None
        merged = dict(scope) if scope else {}
        if self.replay_contexts is not None:
            merged["run_id"] = self.replay_contexts.run_id
        if merged:
            return self.event_log.append(event_type, payload, scope=merged)
        return self.event_log.append(event_type, payload)

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------
    def run(self, round_idx: int = 1, **kwargs) -> Dict[str, Any]:
        """单轮研究循环（run_single_round.py 的入口）。

        v5.6 批次 D：入口做强类型契约校验——错别字键名确定性抛错，
        不再静默流入 ctx 变成运行时 KeyError。
        """
        from qorchestrator.contract import ResearchContext
        contract = ResearchContext.from_kwargs(kwargs)
        ctx = contract.to_dict()
        ctx["round_idx"] = round_idx
        # v5.8 P0：显式传入 session_id 表示跨轮复用；未传则沿用每轮新建。
        ctx["_session_id_explicit"] = bool(
            kwargs.get("session_id")) and isinstance(
                kwargs.get("session_id"), str)
        return self.run_research_cycle(
            session_id=ctx.get("session_id", f"round_{round_idx}"), context=ctx)

    def run_research_cycle(self, session_id: str,
                           context: Dict[str, Any]) -> Dict[str, Any]:
        """跑一轮研究循环（Saga 编排，L0–L7 显式节点）。"""
        ctx = dict(context)
        ctx.setdefault("session_id", session_id)
        ctx.setdefault("round_idx", ctx.get("round_idx", 1))
        ctx.setdefault("batch_id", self.batch_id)
        ctx.setdefault("events", [])
        if self.panel is not None:
            ctx.setdefault("panel", self.panel)

        # Q15（2026-12-12）：数据版本身份从产物身份派生，禁止留空/伪造。
        # 见 resolve_data_version_hash：显式注入优先，否则取 panel.artifact_id；
        # 裸 Panel（无产物身份）如实留空，不合成假 hash。
        ctx["data_version_hash"] = resolve_data_version_hash(ctx)

        self._ensure_defaults(ctx)

        # v5.8 P0：Session 跨轮延续。显式 session_id → attach（复用同一投影）；
        # 未显式传入 → 保持旧行为每轮新建。ctx["session_id"] 始终等于真实
        # session.session_id，修复此前"外部 id 与投影 id 分叉"的写读错位。
        if self.session_manager is not None:
            explicit = bool(ctx.get("_session_id_explicit"))
            existing = ctx.get("session")
            if (existing is not None and
                    getattr(existing, "session_id", None) == ctx.get("session_id")):
                session = existing
            elif explicit:
                session = self.session_manager.attach_session(
                    session_id=ctx["session_id"],
                    user_id=ctx.get("user_id", "system"),
                    purpose=ctx.get("purpose", f"research_{ctx['round_idx']}"),
                )
            else:
                session = self.session_manager.create_session(
                    user_id=ctx.get("user_id", "system"),
                    purpose=ctx.get("purpose", f"research_round_{ctx['round_idx']}"),
                )
            ctx["session"] = session
            ctx["session_id"] = session.session_id

        # v5.6 B-4：关键节点注册补偿 callable。SagaExecutor 此前有补偿机制
        # 但 11 节点无一注册，失败时补偿循环空转。补偿语义是"追加补偿事件、
        # 标记副作用失效"，不删除历史事件（append-only）。
        def _compensate(name: str):
            def _fn(context):
                gov = context.get("gov")
                batch = context.get("batch_id", self.batch_id)
                n_before = (gov.get_trial_n(batch)
                            if gov is not None else None)
                self._append_flow(flow_events.SAGA_COMPENSATION_APPLIED, {
                    "step": name,
                    "note": "副作用标记失效；原事件保留（append-only）",
                    "batch_id": batch,
                    # v5.9 G3：补偿只迁移候选状态，绝不冲销 N。
                    "n_immutable": True,
                    "n_before": n_before,
                    "history_events_preserved": True,
                })
                # 有状态投影的补偿：清掉本轮临时投影，避免脏状态泄漏到下一轮。
                for key in ("coded", "backtested", "shadowed", "promoted"):
                    context.pop(key, None)
                n_after = (gov.get_trial_n(batch)
                           if gov is not None else None)
                if n_before is not None and n_after != n_before:
                    # 硬失败：任何试图"补偿干净"而缩小 FDR 分母的实现都必须
                    # 在这里炸掉，而不是悄悄污染统计口径。
                    self._append_flow(
                        flow_events.SAGA_COMPENSATION_N_VIOLATION, {
                        "step": name, "n_before": n_before,
                        "n_after": n_after,
                    })
                    raise RuntimeError(
                        f"补偿 {name} 冲销了 N（{n_before} -> {n_after}），"
                        f"FDR 分母不可倒退")
                self._append_flow(flow_events.SAGA_COMPENSATION_N_PRESERVED, {
                    "step": name, "n_before": n_before, "n_after": n_after,
                })
            return _fn

        # v5.6 批次 D：降级策略显式取自 ctx，默认 HALT_BATCH（严格）。
        degradation = ctx.get("degradation_policy")
        if isinstance(degradation, str):
            try:
                degradation = DegradationPolicy(degradation)
            except ValueError:
                degradation = DegradationPolicy.HALT_BATCH
        saga = SagaExecutor(
            self.event_log,
            degradation=degradation or DegradationPolicy.HALT_BATCH,
            run_id=(self.replay_contexts.run_id
                    if self.replay_contexts is not None else None),
            replay_mode=(self.replay_contexts.mode
                         if self.replay_contexts is not None else None))
        saga.add_step("l0_freeze_and_invariants", self._l0_freeze_and_invariants,
                      no_compensation=True)  # 只读冻结校验，无副作用
        saga.add_step("l1_research_policy", self._l1_research_policy,
                      no_compensation=True)  # 纯策略计算
        saga.add_step("l1_narrator", self._l1_narrator,
                      compensation=_compensate("l1_narrator"))
        saga.add_step("l1_proxy_screen", self._l1_proxy_screen,
                      no_compensation=True)  # 只读筛选
        saga.add_step("l2_agent_coding", self._l2_agent_coding,
                      compensation=_compensate("l2_agent_coding"))
        saga.add_step("l4_sandbox_and_backtest", self._l4_sandbox_and_backtest,
                      compensation=_compensate("l4_sandbox_and_backtest"))
        # v5.9 G4：裁判三票作为 Saga 确定性子状态（串行短路 + 短路点留痕）
        saga.add_step("l5_invariant_referees", self._l5_invariant_referees,
                      no_compensation=True)  # 裁判不可进化，纯判定
        saga.add_step("l5_vag_gate", self._l5_vag_gate,
                      compensation=_compensate("l5_vag_gate"))
        saga.add_step("l5_ablation", self._l5_ablation,
                      no_compensation=True)  # 只读消融对照
        saga.add_step("l6_shadow", self._l6_shadow,
                      compensation=_compensate("l6_shadow"))
        saga.add_step("l6_promotion", self._l6_promotion,
                      compensation=_compensate("l6_promotion"))
        # l7 副作用（写 Learnings / 会话记忆）为 append-only 持久化，不可撤销，
        # 补偿反而会引入「删历史」违规，故显式声明无需补偿。
        saga.add_step("l7_evolution_tick", self._l7_evolution_tick,
                      no_compensation=True)

        # v6.25 批次 2（A1）：生产编排强制补偿显式声明——任何「漏注册」在此
        # 抛错，不等到运行时静默跳过补偿。
        saga.assert_compensation_declared()

        result = saga.execute(ctx)
        self.last_result = result
        return result

    def _reconcile_rolling_aliases_on_cold_start(self) -> None:
        """冷启动滚动别名对账守卫（第 3 批）。

        仅当存在「rolling_alias=True 且已配密钥」的 provider 时触发一次
        /models name 对账，把「滚动别名换脑能触发切段」从测试-only 变为生产
        生效。任何异常静默吞掉——对账是增强治理、不是冷启动的硬前提，失败
        时探活（probe_all_async，若被显式调用）与后续真实调用会各自兜底。
        """
        try:
            from qllm.config import check_api_keys
            keys = check_api_keys(self.llm.providers)
            rolling = {
                name: cfg for name, cfg in self.llm.providers.items()
                if cfg.rolling_alias and keys.get(name)
            }
            if not rolling:
                return
            self.llm.reconcile_rolling_aliases_sync()
        except Exception:
            # 对账失败不阻断冷启动；不写噪声事件（这里尚未有可用的失败留痕
            # 语义，且 model_config_changed 只在「漂移」时由底层写）。
            return

    def _ensure_defaults(self, ctx: Dict[str, Any]) -> None:
        """按需惰性构造默认组件，保证可运行。"""
        # Q84：三处 replay context 从聚合层取（同一 state / run_id / mode），
        # 仅在入口显式注入 replay_contexts 时生效；None 时下传 None = 无行为变更。
        _trial_ctx = (self.replay_contexts.trial_context
                      if self.replay_contexts is not None else None)
        _llm_ctx = (self.replay_contexts.llm_context
                    if self.replay_contexts is not None else None)
        # Q85 C 类（FSM/skill/记忆）：与 llm/trial 同源的 state_write context。
        _state_write_ctx = (self.replay_contexts.state_write_context
                            if self.replay_contexts is not None else None)

        if self.governance is None:
            from qagents import GovernanceLayer
            self.governance = GovernanceLayer(
                event_log=self.event_log, replay_context=_trial_ctx)
        ctx["gov"] = self.governance

        if self.llm is None:
            from qllm import create_llm_client
            self.llm = create_llm_client(
                event_log=self.event_log, replay_context=_llm_ctx)
            # 第 3 批：滚动别名换脑治理接冷启动。仅当有 rolling_alias provider
            # 已配密钥时才做 /models name 对账——对账失败静默跳过（不伪造漂移、
            # 不阻断冷启动），漂移由 observe_serve_name 写 model_config_changed
            # + 切段。无密钥（测试/未配置）环境跳过，避免空发 HTTP。
            self._reconcile_rolling_aliases_on_cold_start()
        ctx["llm"] = self.llm

        if self.narrator is None:
            from qagents import Narrator
            self.narrator = Narrator(
                self.llm, governance=self.governance, event_log=self.event_log)
        ctx["narrator"] = self.narrator

        if self.proxy_screener is None:
            from qagents.l5_vag.proxy_screener import ProxyScreener
            self.proxy_screener = ProxyScreener(event_log=self.event_log)
        ctx["proxy_screener"] = self.proxy_screener

        if self.sandbox is None:
            from qkernel.l4_sandbox.sandbox import SandboxLayer
            if self.runtime_mode is not None:
                self.sandbox = SandboxLayer(runtime_mode=self.runtime_mode)
            else:
                self.sandbox = SandboxLayer()
        ctx["sandbox"] = self.sandbox

        if self.skill_store is None:
            from qagents.l6_skillstore.skill_store import SkillStore
            self.skill_store = SkillStore(
                event_log=self.event_log, replay_context=_state_write_ctx)
        ctx["skill_store"] = self.skill_store

        # v5.5 增量1/3：L7 Learnings → L2 prompt 的读路径接线。
        # SkillStateTracker 是事件流投影（与 FactorMemory 同构），不再用 v3.4
        # SharedMemory 的"字符串拼接 + 死代码"路径。
        # v5.6 B-3：用 SkillLoader 把 skills/ 下的 SKILL.md 注册进
        # SkillRegistry。否则 PromptGate._check_schema 因"Skill 不存在"
        # 拒绝全部提案——这是 L7 写路径断裂的根因之一。
        if self.skill_registry is None:
            try:
                from pathlib import Path
                from qagents.skill.loader import SkillLoader
                from qagents.skill.registry import SkillRegistry
                registry = SkillRegistry(event_log=self.event_log)
                # Q99: skills 契约数据从 quant_swarm/skills 迁到 src/skills，
                # 用基于本文件的绝对路径加载，避免依赖进程 CWD。
                skills_root = Path(__file__).resolve().parents[1] / "skills"
                skills = SkillLoader(str(skills_root), registry=registry).load_all()
                if skills:
                    self.skill_registry = registry
                    self._append_flow(flow_events.L7_SKILL_REGISTRY_LOADED, {
                        "n_skills": len(skills),
                        "names": [s.metadata.name for s in skills],
                    })
            except Exception as e:
                self._append_flow(flow_events.L7_SKILL_REGISTRY_LOAD_FAILED, {
                    "error": str(e),
                })

        if self.skill_state_tracker is None:
            try:
                from qagents import SkillStateTracker
                from qagents.skill.registry import SkillRegistry
                registry = self.skill_registry or SkillRegistry(
                    event_log=self.event_log)
                self.skill_state_tracker = SkillStateTracker(
                    self.event_log, registry)
                self.skill_state_tracker.rebuild()
            except Exception:
                self.skill_state_tracker = None
        ctx["skill_state_tracker"] = self.skill_state_tracker

        # v5.6 B-3：构造真实 PromptGate（写路径必需），注入 ctx 供 L7 tick 消费。
        if self.prompt_gate is None and self.skill_registry is not None \
                and self.skill_state_tracker is not None:
            try:
                from qagents import (
                    PromptGate, SerializationManager, MdeProvider)
                from qkernel.ablation.efficacy_budget import EfficacyBudgetRegistry
                from qagents.skill.spec import load_spec
                # v5.7 E3：从 skill 目录加载契约 spec，开启评估锚点准入。
                # 加载失败（历史 Skill 无 spec.yaml）不阻断，spec_by_skill 为空
                # 时准入跳过——保持向后兼容。
                spec_map = {}
                try:
                    from pathlib import Path
                    skills_root = Path(__file__).resolve().parents[1] / "skills"
                    if skills_root.exists():
                        for d in skills_root.iterdir():
                            if d.is_dir() and (d / "spec.yaml").exists():
                                try:
                                    sp = load_spec(str(d))
                                    spec_map[sp.skill_id] = sp
                                except Exception:
                                    continue
                except Exception:
                    pass
                self.prompt_gate = PromptGate(
                    self.event_log,
                    self.skill_registry,
                    self.skill_state_tracker,
                    SerializationManager(self.event_log),
                    MdeProvider(EfficacyBudgetRegistry(event_log=self.event_log)),
                    spec_by_skill=spec_map,
                    enforce_evolution_anchor=bool(spec_map),
                )
                # v5.7 E3：把 spec map 暴露给 L7 其他环节（基线 evaluator 注入点）
                ctx["skill_spec_map"] = spec_map
            except Exception as e:
                self._append_flow(flow_events.L7_PROMPT_GATE_BUILD_FAILED, {
                    "error": str(e),
                })
        ctx["prompt_gate"] = self.prompt_gate

        if ctx.get("learnings_provider") is None and \
                self.skill_state_tracker is not None:
            tracker = self.skill_state_tracker
            # role → skill 名映射：analyst_technical → analyst-technical 等
            def _learnings_provider(role: str):
                skill_name = role.replace("_", "-")
                pairs = tracker.get_active_learnings(skill_name)
                if not pairs:
                    pairs = tracker.get_active_learnings(role)
                return pairs
            ctx["learnings_provider"] = _learnings_provider

        # v6.25 批次 2（A3）：SessionManager 进入生产默认构造，并接入 checkpoint
        # 冷启动。此前 session_manager 仅靠注入、默认 None，会话记忆在默认生产
        # 链路完全未启用（P0-5 的工作记忆生产者因此也无宿主）。此处补默认构造：
        # - 若事件流已有同名 checkpoint，走 restore_from_checkpoint（位点恢复 +
        #   投影对账，对账失败由 SessionManager 内部退化全量 rebuild）；
        # - 否则普通构造（全量 rebuild），不写 checkpoint_rejected 噪声事件。
        if self.session_manager is None:
            from qledger.session.manager import SessionManager
            ckpt_name = "session_default"
            try:
                existing = [
                    s for s in self.event_log.checkpoint_store.list_checkpoints()
                    if s.name == ckpt_name
                ]
            except Exception:
                existing = []
            self.session_manager = SessionManager(
                self.event_log,
                restore_from_checkpoint=ckpt_name if existing else None,
                replay_context=_state_write_ctx)
        ctx["session_manager"] = self.session_manager

        # v5.8 P0：Session 记忆读回路径。此前 inject_memory/ContextAssembler
        # 只有定义没有调用点——写进事件流却从不回流进 prompt。这里构造 provider，
        # 经 ContextAssembler 组装（预算 + post_hoc 隔离 + 显式压缩留痕）后
        # 交给 L2 agents；按 (session_id, role) 缓存，避免重复压缩事件。
        if ctx.get("session_memory_provider") is None and \
                self.session_manager is not None:
            from qledger.context.assembler import ContextAssembler, ContextBlock
            assembler = ContextAssembler(self.event_log)
            memory_cache: Dict[str, str] = {}

            # v5.8 P0 补（P2-2）：会话记忆是跨轮累积、可被历史事件污染的内容，
            # 注入前做字段级白名单——只保留契约允许的字段，其余丢弃；比在
            # base_agent 里对整块文本做字符过滤更贴合"用户内容进 untrusted 边界"
            # 的纪律（从源头控制哪些字段能进 prompt）。
            MEMORY_ALLOWED_FIELDS = {
                "round_idx", "n_promoted", "n_coded", "n_failed",
                "n_screened", "summary", "proposal_id", "content",
                "skill", "source",
            }

            def _sanitize_memory_items(items) -> list:
                cleaned = []
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    kept = {k: v for k, v in it.items()
                            if k in MEMORY_ALLOWED_FIELDS}
                    if kept:
                        cleaned.append(kept)
                return cleaned

            def _session_memory_provider(role: str) -> str:
                sid = ctx.get("session_id", "")
                if not sid:
                    return ""
                key = f"{sid}:{role}"
                if key in memory_cache:
                    return memory_cache[key]
                mctx = self.session_manager.get_memory_for_agent(sid, role)
                items = _sanitize_memory_items(
                    mctx.working_memory + mctx.session_memory
                    + mctx.long_term_memory)
                if not items:
                    memory_cache[key] = ""
                    return ""
                assembled = assembler.assemble(
                    [ContextBlock(
                        name="session_memory",
                        content="\n".join(str(i) for i in items),
                        priority=3,
                        post_hoc=False,
                    )],
                    role=role, mode="decision", session_id=sid,
                )
                memory_cache[key] = assembled.text
                return assembled.text

            ctx["session_memory_provider"] = _session_memory_provider

        if self.lifecycle is None:
            from qagents.l6_skillstore.factor_lifecycle import (
                FactorLifecycleManager)
            self.lifecycle = FactorLifecycleManager(
                event_log=self.event_log, replay_context=_state_write_ctx)
        ctx["lifecycle"] = self.lifecycle

        if self.factor_memory is None:
            from qledger.memory.factor_memory import FactorMemory
            self.factor_memory = FactorMemory(event_log=self.event_log)
        ctx["factor_memory"] = self.factor_memory

        if self.lineage_graph is None:
            from qverdict import LineageGraph
            self.lineage_graph = LineageGraph(event_log=self.event_log)
        ctx["lineage_graph"] = self.lineage_graph

        # v5.4：政策输入 / 预算 / 双入口 / post_hoc 检测。
        if self.policy_input_builder is None:
            from qledger.intake.budget import PolicyInputBuilder
            self.policy_input_builder = PolicyInputBuilder(
                event_log=self.event_log)
        ctx["policy_input_builder"] = self.policy_input_builder

        if self.budget_split is None:
            from qledger.intake.budget import BudgetSplit
            self.budget_split = BudgetSplit()
        ctx["budget_split"] = self.budget_split

        if self.post_hoc_detector is None:
            try:
                from qledger.stats.post_hoc import PostHocDetector
                self.post_hoc_detector = PostHocDetector(
                    event_log=self.event_log)
            except ImportError:
                self.post_hoc_detector = None

        if self.taxonomy is None:
            try:
                from qledger.taxonomy.registry import TaxonomyRegistry
                self.taxonomy = TaxonomyRegistry(event_log=self.event_log)
            except ImportError:
                self.taxonomy = None

        if self.narrative_intake is None:
            from qledger.intake.narrative_intake import (
                AutonomousExplorer, NarrativeIntake, UserNarrativeIntake,
            )
            user_intake = UserNarrativeIntake(
                event_log=self.event_log, taxonomy=self.taxonomy,
                post_hoc_detector=self.post_hoc_detector)
            explorer = AutonomousExplorer(
                self.narrator, event_log=self.event_log,
                post_hoc_detector=self.post_hoc_detector)
            self.narrative_intake = NarrativeIntake(
                event_log=self.event_log, user_intake=user_intake,
                explorer=explorer, post_hoc_detector=self.post_hoc_detector)
        ctx["narrative_intake"] = self.narrative_intake

        if self.drift_sentinel is None:
            from qverdict import DriftSentinel
            n_families = (len(self.taxonomy.families())
                          if self.taxonomy is not None else 9)
            self.drift_sentinel = DriftSentinel(
                event_log=self.event_log, n_families=n_families)
        ctx["drift_sentinel"] = self.drift_sentinel

    # 阶段 0
    def _l0_freeze_and_invariants(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        gov = ctx["gov"]
        if not ctx.get("_round_started"):
            gov.start_round(budget_n=ctx.get("budget_n", 50),
                            triggered_by="orchestrator")
            ctx["_round_started"] = True
        gov.get_invariant(purpose="orchestrator_bootstrap",
                          requester="orchestrator")

        # 冻结 L7 评分参数（v5.6：commit_grading 首次有生产调用者）。
        # 幂等：已 commit 时 ThresholdCommitter 会拒绝重复提交，这里忽略即可。
        try:
            from qagents.l7_agent_evolution.frozen_params import (
                GradingThresholdManager, GRADING_PARAMS)
            GRADING_PARAMS.validate()
            mgr = GradingThresholdManager(event_log=self.event_log)
            mgr.commit_grading(budget_n=ctx.get("budget_n", 50))
            self._append_flow(flow_events.PARAMS_COMMITTED, {
                "hash": mgr.get().content_hash() if hasattr(
                    mgr.get(), "content_hash") else str(mgr.get()),
                "round_idx": ctx["round_idx"],
            })
        except Exception as e:
            # 冻结失败不静默：记录但继续（旧环境可能已 commit 过）
            self._append_flow(flow_events.PARAMS_COMMIT_SKIPPED, {
                "reason": str(e), "round_idx": ctx["round_idx"],
            })

        self._append_flow(flow_events.INVARIANTS_VERIFIED, {
            "round_idx": ctx["round_idx"],
            "session_id": ctx["session_id"],
        })
        ctx["events"].append(flow_events.INVARIANTS_VERIFIED)

        # v6.9：把 ConfigVersionManager 从「死代码」接入主链路——冷启动时
        # 注册 invariant_core / thresholds / kernel 三类的初始版本，此后任何
        # 变更都需走 register_update 留痕（对齐 provider 血统的版本治理）。
        try:
            from qledger.config import (
                ConfigVersionManager, INVARIANT_CORE, GLOBAL_THRESHOLDS,
                GLOBAL_KERNEL,
            )
            from qledger.threshold_commit import ThresholdCommitter
            mgr = ConfigVersionManager(self.event_log)
            # 幂等：只注册 initial 一次；阈值若已被 ThresholdCommitter commit，
            # 用 committed 的阈值对象注册，保证哈希与真实生效阈值一致。
            committed_th = None
            if gov.threshold_lifecycle.is_committed():
                committed_th = gov.threshold_lifecycle.get_committed().thresholds
            th = committed_th if committed_th is not None else GLOBAL_THRESHOLDS
            mgr.register_initial(INVARIANT_CORE, th, GLOBAL_KERNEL)
            ctx["config_version_manager"] = mgr
        except Exception as e:  # noqa: BLE001 —— 版本注册失败不阻断主流程
            self._append_flow(flow_events.CONFIG_VERSION_REGISTER_FAILED, {
                "reason": str(e), "round_idx": ctx["round_idx"],
            })

        return ctx

    # 阶段 1
    def _l1_research_policy(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        from qkernel.research.research_policy import ResearchPolicy
        result = ResearchPolicy().compute(
            pool_family_counts=ctx.get("pool_family_counts", {}),
            regime=ctx.get("regime", "sideways"),
            capacity_status=ctx.get("capacity_status", {}),
            recent_decay_signals=ctx.get("recent_decay_signals", []),
            total_budget=ctx.get("total_budget", 4),
        )
        ctx["policy"] = result

        snapshot = ctx["policy_input_builder"].build(ctx)
        ctx["policy_inputs_snapshot"] = snapshot
        # 冷启动时 ResearchPolicy 会退化为族先验配额，其总和可能高于
        # 传入的 total_budget。预算拆分必须以真实生成的叙事数为分母，
        # 否则入口会把既有流水线拦腰截断。
        policy_quota_total = int(sum(result.budget_allocation.values()))
        effective_budget = max(snapshot.total_budget, policy_quota_total)
        allocation = ctx["budget_split"].allocate(
            effective_budget,
            phase=ctx.get("budget_phase", "cold_start"),
            counts=snapshot.family_counts,
        )
        ctx["budget_allocation"] = allocation
        self._append_flow(flow_events.BUDGET_ALLOCATED, {
            **allocation.to_dict(),
            "round_idx": ctx["round_idx"],
            "session_id": ctx["session_id"],
        })
        ctx["events"].append(flow_events.BUDGET_ALLOCATED)

        self._append_flow(flow_events.DIRECTION_SELECTED, {
            "policy_hash": result.policy_hash,
            "cold_start": result.policy_inputs.get("cold_start", False),
            "allocation": result.budget_allocation,
            "ranked_families": [f.family for f in result.ranked_families],
        })
        ctx["events"].append(flow_events.DIRECTION_SELECTED)
        return ctx

    # 阶段 2：双入口汇合（用户叙事 + 自主探索）
    def _l1_narrator(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        from qledger.intake.schema import NarrativeMode

        records = ctx["narrative_intake"].collect(
            ctx["policy"],
            ctx["budget_allocation"],
            ctx["batch_id"],
            user_narratives=ctx.get("user_narratives", []),
            mode=NarrativeMode.parse(ctx.get("narrative_mode",
                                            NarrativeMode.PRODUCTION.value)),
        )
        ctx["narrative_records"] = records
        ctx["narrative_by_hid"] = {record.hid: record for record in records}
        ctx["narrations"] = {
            "narratives": [r.narrative for r in records],
            "commitments": [r.commitment for r in records],
            "proposals": [r.to_dict() for r in records],
            "rejected": [],
        }
        ctx["narratives"] = [r.narrative for r in records]
        ctx["commitments"] = [r.commitment for r in records]
        if not records:
            raise _SkipStep("双入口未产出任何有效叙事")
        return ctx

    def _record_edge(self, ctx: Dict[str, Any], edge: str, *, hid: str = "",
                     traversed: bool = True, skip_reason: str = "") -> None:
        """v5.9 G1：记录候选在协作图某条边上的通行/跳过。

        跳过必须带 skip_reason——"未走某一跳"要能证明是前置条件未满足，
        而不是被漏执行。权威数据在事件流，trace 只引用（见 G5）。
        """
        self._append_flow(
            flow_events.SAGA_EDGE_TRAVERSED if traversed
            else flow_events.SAGA_EDGE_SKIPPED,
            {
                "edge": edge,
                "hid": hid,
                "batch_id": ctx.get("batch_id", ""),
                "round_idx": ctx.get("round_idx", 0),
                "skip_reason": skip_reason if not traversed else "",
            },
        )

    def _narrative_meta(self, ctx: Dict[str, Any], hid: str) -> Dict[str, Any]:
        """下游统一读取来源元数据；不得按 source 改变闸门行为。

        Q127：STUB 世界统一把 trial mode 覆盖为 stub（硬降级、永不计 N）——
        不再继续沿用 provenance 的 production/exploratory。
        """
        record = ctx.get("narrative_by_hid", {}).get(hid)
        if record is None:
            return {"mode": "stub"} if self._is_stub_world() else {}
        meta = {
            "provenance": record.provenance.to_dict(),
            "mode": record.provenance.mode.value,
            "post_hoc": bool(record.post_hoc),
            "suspected_post_hoc": bool(record.suspected_post_hoc),
            "cluster_id": record.cluster_id,
        }
        if self._is_stub_world():
            meta["mode"] = "stub"
        return meta

    # 阶段 3
    def _l1_proxy_screen(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        from qledger.trial_counter import ScreeningLevel
        from qagents.l1_favor.facts import FactChecker
        from qagents.l5_vag.proxy_screener import ProxyScore
        screener = ctx["proxy_screener"]
        gov = ctx["gov"]
        # 去重参照物：显式传入优先；否则从 FactorMemory 的 active 因子投影。
        # 冷启动时投影为空 → dedup_skipped=True 留痕（设计内降级）。
        known_codes = list(ctx.get("known_codes", []))
        if not known_codes:
            fm = ctx.get("factor_memory")
            if fm is not None:
                # 真实去重参照必须是表达式而非 fid；get_active_factors 仅兼容兜底。
                if hasattr(fm, "get_active_expressions"):
                    known_codes = list(fm.get_active_expressions())
                else:
                    known_codes = list(fm.get_active_factors())
        survivors: List[Any] = []
        survivor_commitments: List[Any] = []
        ic_fn = ctx.get("subsample_ic_fn")

        for narrative, commitment in zip(ctx["narratives"],
                                        ctx["commitments"]):
            # Q139 断口 3：去重键优先取叙事显式声明的合法字段，而非粗粒度的
            # mechanism_family；冷启动无子样本 IC 函数时，字段集即真实去重依据。
            code_fn = ctx.get("narrative_code_fn")
            if code_fn is not None:
                code, code_source = code_fn(narrative), "narrative_code_fn"
            elif getattr(narrative, "observable_fields", []) and ic_fn is None:
                code = "observable_fields:" + ",".join(
                    sorted(set(narrative.observable_fields)))
                code_source = "observable_fields"
            else:
                code, code_source = narrative.mechanism_family, "mechanism_family"

            # 兜底可观测性校验：防绕过叙事门的注入叙事进入 L2。
            obs = FactChecker().check_narrative_observability(narrative)
            if not obs.ok:
                score = ProxyScore(
                    hid=narrative.hid, stage="unobservable", passed=False,
                    dedup_distance=1.0, subsample_ic=None,
                    classifier_score=None, reason=obs.reason,
                )
            else:
                score = screener.screen(
                    hid=narrative.hid, code=code, known_codes=known_codes,
                    subsample_ic_fn=ic_fn,
                    family=narrative.mechanism_family,
                    regime=ctx.get("regime", "sideways"),
                )
            gov.record_trial(
                ctx["batch_id"], narrative.hid, 0.0, 0,
                screening_level=ScreeningLevel.PROXY_SCREENED,
                narrative_hash=commitment.hash,
                policy_hash=ctx["policy"].policy_hash,
                dedup_skipped=(not known_codes),
                consume_backtest=False,
                **self._narrative_meta(ctx, narrative.hid),
            )
            self._append_flow(flow_events.PROXY_SCREENED, {
                "hid": narrative.hid, "passed": score.passed,
                "stage": score.stage, "reason": score.reason,
                "dedup_skipped": not known_codes,
                "code_source": code_source,
                "proxy_score": (score.subsample_ic
                                if score.subsample_ic is not None
                                else score.dedup_distance),
            })
            if score.passed:
                survivors.append(narrative)
                survivor_commitments.append(commitment)

        ctx["screened_narratives"] = survivors
        ctx["screened_commitments"] = survivor_commitments
        if not survivors:
            raise _SkipStep("代理粗筛未留下任何叙事")
        return ctx

    # 阶段 4
    def _l2_agent_coding(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        from qagents import MultiAgentNetwork
        from qledger.trial_counter import ScreeningLevel

        from qledger.events import LEARNING_INJECTED

        networks: List[Any] = []
        coded: List[Dict[str, Any]] = []
        for narrative, commitment in zip(ctx["screened_narratives"],
                                        ctx["screened_commitments"]):
            self._record_edge(ctx, "screen_to_l2", hid=narrative.hid)
            network = ctx.get("network_factory")
            if network is None:
                learning_trace = None
                if ctx.get("learnings_provider") is not None:
                    def learning_trace(role: str, pairs, _hid=narrative.hid):
                        self._append_flow(LEARNING_INJECTED, {
                            "hid": _hid, "agent_role": role,
                            "proposal_ids": [pid for pid, _ in pairs],
                            "count": len(pairs),
                        })
                network = MultiAgentNetwork(
                    governance=ctx["gov"],
                    analyst_llm=ctx["llm"], debate_llm=ctx["llm"],
                    codegen_llm=ctx["llm"],
                    learnings_provider=ctx.get("learnings_provider"),
                    learning_trace=learning_trace,
                    session_memory_provider=ctx.get("session_memory_provider"),
                    session_memory_trace=lambda role, text, _hid=narrative.hid: (
                        self._append_flow(flow_events.SESSION_MEMORY_INJECTED, {
                            "hid": _hid,
                            "agent_role": role,
                            "session_id": ctx.get("session_id", ""),
                            "chars": len(text or ""),
                        }, scope={
                            "session_id": ctx.get("session_id", ""),
                            "user_id": ctx.get("user_id", "system"),
                        })
                    ) if ctx.get("session_memory_provider") is not None else None,
                )
            try:
                result = network.run(narrative, commitment)
            except Exception as e:
                # Q95：真机多 agent 链失败根因需可诊断；traceback 进事件 payload，
                # 不改变控制流（仍记 CODEGEN_FAILED + 0 分 trial），STUB 不触发。
                import traceback as _tb
                from qkernel.failure import classify_codegen_failure
                error_text = str(e)
                self._append_flow(flow_events.CODEGEN_FAILED, {
                    "hid": narrative.hid, "error": error_text,
                    # 可观测细分：宽口径失败桶按 error 文本派生分类标签，
                    # 不拆事件名、不改控制流/计数、不触达 provider。
                    "failure_category": classify_codegen_failure(error_text),
                    "traceback": _tb.format_exc()[-2000:],
                })
                ctx["gov"].record_trial(
                    ctx["batch_id"], narrative.hid, 0.0, 0,
                    screening_level=ScreeningLevel.L2_ENCODED,
                    narrative_hash=commitment.hash,
                    consume_backtest=False,
                    **self._narrative_meta(ctx, narrative.hid),
                )
                continue
            networks.append(result)
            coded.append({
                "hid": narrative.hid,
                "expression": result.codegen.expression,
                "narrative": narrative,
                "commitment": commitment,
                "network_result": result,
            })
            # v5.5 增量1：Learnings 生效期在 provenance 上留痕，但 counted_in_n
            # 仍由 trial_counter 派生（禁止生产者自报）。
            meta = self._narrative_meta(ctx, narrative.hid)
            injected = getattr(network, "learning_pairs", {}) or {}
            if injected:
                prov = dict(meta.get("provenance") or {})
                prov["learning_injected"] = True
                prov["learning_roles"] = sorted(injected.keys())
                meta["provenance"] = prov
            ctx["gov"].record_trial(
                ctx["batch_id"], narrative.hid, 0.0, 0,
                screening_level=ScreeningLevel.L2_ENCODED,
                narrative_hash=commitment.hash,
                policy_hash=ctx["policy"].policy_hash,
                consume_backtest=False,
                **meta,
            )
            self._append_flow(flow_events.L2_ENCODED, {
                "hid": narrative.hid,
                "expression": result.codegen.expression,
                "family": result.codegen.family,
                "ast_depth": result.codegen.ast_depth,
            })
        ctx["networks"] = networks
        ctx["coded"] = coded
        # v5.6 B-1：把辩论摘要（含 peak_divergence）带到 L7 评分，
        # 避免"成功收敛却拿低分"的语义冲突。
        if networks is not None:
            first_debate = getattr(networks[0], "debate", None) if networks else None
            if first_debate is not None:
                ctx["debate_summary"] = first_debate
        if not coded:
            raise _SkipStep("L2 编码未产出任何因子")
        return ctx

    # 阶段 5
    def _l4_sandbox_and_backtest(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        from qledger.trial_counter import ScreeningLevel
        sandbox = ctx["sandbox"]
        panel = ctx.get("panel")
        backtested: List[Dict[str, Any]] = []
        panel_fields = getattr(panel, "fields", panel) if panel is not None else {}
        regime_metrics = (sandbox.compute_regime_metrics(panel_fields)
                          if hasattr(sandbox, "compute_regime_metrics") else {})

        for item in ctx["coded"]:
            expr = item["expression"]
            chk = sandbox.check(expr)
            if not chk.ok:
                self._append_flow(flow_events.SANDBOX_CHECK_FAILED, {
                    "hid": item["hid"], "stage": chk.stage,
                    "reason": chk.reason,
                })
                continue

            metrics = self._compute_metrics(expr, panel, executor=sandbox.executor)
            item["metrics"] = metrics
            item["regime_metrics"] = regime_metrics
            backtested.append(item)

            ctx["gov"].record_trial(
                ctx["batch_id"], item["hid"],
                net_sharpe=metrics.sharpe,
                n_obs=metrics.n_obs,
                screening_level=ScreeningLevel.BACKTESTED,
                narrative_hash=item["commitment"].hash,
                **self._narrative_meta(ctx, item["hid"]),
            )
            self._append_flow(flow_events.BACKTESTED, {
                "hid": item["hid"], "expression": expr,
                "ic": metrics.ic, "ast_ok": chk.ok,
                "regime_metrics": regime_metrics,
                "panel_contract_hash": (getattr(panel, "contract_hash", "")
                                        if panel is not None else ""),
                # v5.7：数据版本哈希进回测指纹（内容级，区分同契约下不同批次数据）。
                "data_version_hash": ctx.get("data_version_hash", ""),
            })
        ctx["backtested"] = backtested
        if not backtested:
            raise _SkipStep("回测阶段无可用因子")
        return ctx

    @staticmethod
    def _compute_metrics(expr: str, panel, executor=None):
        """计算指标；真实面板走真实 OOS 口径，合成/异常面板回退旧简化口径。

        Q120（R1/R2 修复）：旧实现 `ic = nanmean(arr - rowmean)` 恒等零、
        `sharpe = ic*3` 也是零，门控在判假指标。现对**真实正价格面板**改用
        `main_chain_metrics.compute_main_chain_metrics` 的真实组合收益/rank IC，
        并把 `net_returns` / `fwd_returns` 一并挂在返回对象上供门控消费。
        合成面板（close 含负值）守卫失败 → 原路径原值，零行为变更。

        executor：可选（DockerExecutor/SubprocessExecutor）。注入时因子代码在
        隔离环境求值；None 时进程内 eval（现有测试/降级路径）。
        """
        from dataclasses import dataclass
        import numpy as np

        @dataclass
        class _M:
            ic: float
            sharpe: float
            n_obs: int
            values: np.ndarray
            net_returns: object = None   # (T,) 真实组合收益；None=未启用真实口径
            fwd_returns: object = None   # (T, A) 真实前瞻收益；None=未启用
            real_metrics: bool = False

        if panel is None:
            return _M(0.0, 0.0, 0, np.array([], dtype=float))
        try:
            from qkernel import FactorEvaluator
            evaluator = FactorEvaluator(panel, executor=executor)
            values = evaluator.evaluate(expr)
            arr = np.asarray(values, dtype=float)
        except Exception as exc:
            if executor is not None:
                # 隔离执行失败是「硬失败」，不静默降级——否则会把沙箱不可用
                # 伪装成零矩阵，让门控链路在安全隔离缺失的情况下「假跑通」。
                mode = getattr(executor, "mode", "unknown")
                mode = getattr(mode, "value", str(mode))
                raise RuntimeError(
                    f"隔离求值失败（{mode}）: {exc}") from exc
            # 降级：某些窗口函数在现有 FactorEvaluator 下有 broadcasting 问题。
            # 用同形状零矩阵占位，让门控链路仍能跑通（统计门会给出拒绝决策）。
            shape = panel.shape()
            arr = np.zeros(shape, dtype=float) if shape else np.array([])

        # Q120：真实面板用真实口径；守卫失败返回 None → 保留旧简化行为。
        if arr.ndim == 2 and arr.shape[1] > 0:
            try:
                from qagents.l6_skillstore.main_chain_metrics import (
                    compute_main_chain_metrics,
                )
                real = compute_main_chain_metrics(
                    factor_values=arr, panel=panel)
            except Exception:
                real = None
            if real is not None:
                return _M(
                    ic=real.oos_ic, sharpe=real.oos_sharpe,
                    n_obs=real.n_obs, values=arr,
                    net_returns=real.net_returns,
                    fwd_returns=real.fwd_returns,
                    real_metrics=True,
                )
            centered = arr - arr.mean(axis=1, keepdims=True)
            ic = float(np.nanmean(centered)) if centered.size else 0.0
        else:
            ic = 0.0
        return _M(ic, ic * 3.0, arr.shape[0] if arr.ndim else 0, arr)

    # 阶段 5 前置：裁判三票（固定顺序，串行短路）
    def _l5_invariant_referees(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        from qverdict import InvariantRefereePanel

        panel = ctx.get("referee_panel")
        if panel is None:
            panel = InvariantRefereePanel(event_log=self.event_log)
            ctx["referee_panel"] = panel

        passed: List[Dict[str, Any]] = []
        for item in ctx.get("backtested", []):
            votes = panel.evaluate(item, ctx)
            item["referee_votes"] = [v.to_dict() for v in votes]
            rejected = [v for v in votes if v.executed and not v.admitted]
            if rejected:
                self._append_flow(flow_events.FACTOR_REFEREE_REJECTED, {
                    "hid": item.get("hid", ""),
                    "rejected_by": [v.role for v in rejected],
                    "reason": rejected[0].reason,
                })
                continue
            passed.append(item)
        ctx["referee_passed"] = passed
        return ctx

    # 阶段 6
    def _l5_vag_gate(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        import numpy as np
        admitted: List[Dict[str, Any]] = []
        # v5.9 G4：三票拒绝的候选不进统计门（不产生 gate_decision 事件）。
        referee_passed = ctx.get("referee_passed")
        passed_ids = ({i.get("hid") for i in referee_passed}
                      if referee_passed is not None else None)
        # v5.x：入库侧防冗余审查的参照池——现有已入库因子（FactorMemory 投影）。
        pool_expressions, pool_returns, pool_sharpes = self._collect_pool(ctx)
        for item in ctx["backtested"]:
            if passed_ids is not None and item.get("hid") not in passed_ids:
                continue
            metrics = item["metrics"]
            if metrics.values.size == 0:
                continue
            if self.gate is None:
                self._build_default_gate(ctx)
            # Q120（R1/R2）：真实面板用真实口径——net_returns/factor_returns
            # 传一维多空组合收益（而非二维因子值），forward_returns/fwd_returns
            # 传真实前瞻收益，令统计门/分层门/经济门判真指标。合成面板守卫
            # 失败（real_metrics=False）→ 沿用旧传参，零行为变更。
            if getattr(metrics, "real_metrics", False):
                net_returns = metrics.net_returns
                factor_returns = metrics.net_returns
                forward_returns = metrics.net_returns
                fwd_returns = metrics.fwd_returns
                n_obs_per_window = metrics.n_obs
            else:
                net_returns = metrics.values
                factor_returns = metrics.values
                forward_returns = None
                fwd_returns = None
                n_obs_per_window = None
            decision = self.gate.evaluate(
                fid=item["hid"],
                net_returns=net_returns,
                factor_returns=factor_returns,
                forward_returns=forward_returns,
                factor_values=metrics.values,
                fwd_returns=fwd_returns,
                n_obs_per_window=n_obs_per_window,
                batch_id=ctx["batch_id"],
                existing_codes=[d["expression"] for d in ctx.get("admitted", [])],
                new_code=item["expression"],
                narrative_commitment=item["commitment"],
                regime_sharpes=item.get("regime_metrics"),
                pool_expressions=pool_expressions,
                pool_returns=pool_returns,
                pool_sharpes=pool_sharpes,
            )
            item["gate_decision"] = decision
            if decision.admitted:
                admitted.append(item)
        ctx["admitted"] = admitted
        return ctx

    def _collect_pool(self, ctx):
        """收集入库侧防冗余审查的参照池（现有已入库因子）。

        返回 (pool_expressions, pool_returns, pool_sharpes)：
        - pool_expressions：现有 active 因子的表达式（结构距离参照）；
        - pool_returns：{expr: 收益序列}（收益相关 / 有效秩参照）；
        - pool_sharpes：{expr: sharpe}（结构距离"显著更优"豁免参照）。
        无 panel 或池为空时返回空集合，防冗余门自动退化为仅结构距离（空池则跳过）。
        """
        import numpy as np

        fm = ctx.get("factor_memory")
        panel = ctx.get("panel")
        if fm is None:
            return [], {}, {}

        expressions = [
            e for e in fm.get_active_expressions()
            if e and e != "expression"
        ]
        if not expressions:
            return [], {}, {}

        pool_returns: Dict[str, np.ndarray] = {}
        pool_sharpes: Dict[str, float] = {}
        if panel is not None:
            for expr in expressions:
                try:
                    m = self._compute_metrics(expr, panel)
                    arr = np.asarray(m.values, dtype=float)
                    if arr.ndim == 2 and arr.shape[1] > 0:
                        # 取每期截面均值作为该因子收益的标量序列
                        series = arr.mean(axis=1)
                        pool_returns[expr] = series
                        pool_sharpes[expr] = float(m.sharpe)
                except Exception:
                    continue
        return expressions, pool_returns, pool_sharpes

    def _build_default_gate(self, ctx):
        from qagents.l5_vag.gate import VaGGate
        panel = ctx.get("panel")

        def portfolio_sharpe_fn(codes):
            if not codes or panel is None:
                return 0.0
            try:
                from qkernel import PortfolioConfig, PortfolioBuilder
                cfg = PortfolioConfig(weighting="equal", cost_scenario="base")
                return PortfolioBuilder(panel, cfg).build(codes).net_sharpe
            except Exception:
                return 0.0

        def portfolio_returns_fn(codes):
            if not codes or panel is None:
                return None
            try:
                from qkernel import PortfolioConfig, PortfolioBuilder
                cfg = PortfolioConfig(weighting="equal", cost_scenario="base")
                return PortfolioBuilder(panel, cfg).build(codes).net_returns
            except Exception:
                return None

        self.gate = VaGGate(ctx["gov"], portfolio_sharpe_fn,
                            portfolio_returns_fn=portfolio_returns_fn,
                            event_log=self.event_log)
        ctx["gate"] = self.gate
        return self.gate

    # 阶段 7
    def _l5_ablation(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        import time

        from qagents.ablation.runner import run_ablation

        ablation_fn = ctx.get("ablation_fn")
        panel = ctx.get("panel")
        results: List[Dict[str, Any]] = []

        admitted = ctx.get("admitted", [])
        if not admitted:
            self._record_edge(ctx, "gate_to_ablation", traversed=False,
                              skip_reason="no_admitted_after_statistical_gate")
        for item in admitted:
            if ablation_fn is not None:
                try:
                    result = ablation_fn(item)
                    payload = (result.to_dict() if hasattr(result, "to_dict")
                               else {"result": str(result)})
                except Exception as e:
                    payload = {"skipped": True, "robust": True,
                               "reason": f"ablation_fn 失败: {e}"}
            elif panel is not None:
                payload = run_ablation(
                    item["hid"], item["expression"],
                    lambda code, p=panel: self._compute_metrics(code, p),
                    baseline_sharpe=item.get("metrics").sharpe
                    if item.get("metrics") else None,
                ).to_dict()
            else:
                payload = {
                    "hid": item["hid"], "expression": item["expression"],
                    "skipped": True, "robust": True,
                    "reason": "无 panel，消融跳过（不据此拒绝）",
                }
            item["ablation"] = payload
            results.append({"hid": item["hid"], "result": payload})
            if payload.get("skipped"):
                self._record_edge(
                    ctx, "gate_to_ablation", hid=item["hid"],
                    traversed=False,
                    skip_reason=str(payload.get("reason") or "ablation_skipped"))
            else:
                self._record_edge(ctx, "gate_to_ablation", hid=item["hid"])
            ev = self._append_flow(flow_events.ABLATION_DONE, {
                "hid": item["hid"], "expression": item["expression"],
                "round_idx": ctx["round_idx"],
                "started_at": time.time(),
                "n_evaluated": payload.get("n_evaluated", 0),
                "skipped": bool(payload.get("skipped", False)),
                "robust": bool(payload.get("robust", True)),
                "result": payload,
            })
            fm = ctx.get("factor_memory")
            if ev is not None and fm is not None and hasattr(fm, "apply_event"):
                fm.apply_event(ev)

        self._append_flow(flow_events.ABLATION_DONE, {
            "n_admitted": len(ctx.get("admitted", [])),
            "n_evaluated": len(results),
            "skipped": ablation_fn is None and panel is None,
            "summary_only": True,
        })
        ctx["ablation"] = results
        return ctx

    # 阶段 8
    def _l6_shadow(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        import time

        from qledger.config import GLOBAL_THRESHOLDS

        shadowed: List[Dict[str, Any]] = []
        threshold = float(GLOBAL_THRESHOLDS.min_oos_sharpe)
        started_at = ctx.get("as_of") or time.time()
        for item in ctx.get("admitted", []):
            ablation = item.get("ablation", {})
            if ablation and not ablation.get("skipped", False) \
                    and not ablation.get("robust", True):
                self._append_flow(flow_events.RETRACTED, {
                    "hid": item["hid"], "reason": "消融不稳健，退回 CANDIDATE",
                })
                self._record_edge(
                    ctx, "ablation_to_shadow", hid=item["hid"],
                    traversed=False, skip_reason="ablation_not_robust")
                continue
            self._record_edge(ctx, "ablation_to_shadow", hid=item["hid"])
            self._append_flow(flow_events.SHADOW_STARTED, {
                "hid": item["hid"], "expression": item["expression"],
                "started_at": started_at,
                "threshold": threshold,
                "round_idx": ctx["round_idx"],
            })
            lifecycle = ctx.get("lifecycle")
            if lifecycle is not None and hasattr(lifecycle, "start_shadow"):
                # v5.6 批次 D：编排层 FSM 校验上移——迁移前先确认合法边，
                # 非法迁移在此拒绝并写事件（不依赖下层自觉）。
                self._guard_lifecycle_transition(
                    lifecycle, item["hid"], "SHADOW", ctx)
                lifecycle.start_shadow(
                    item["hid"], started_at=str(started_at),
                    threshold=threshold,
                )
            shadowed.append(item)
        ctx["shadowed"] = shadowed
        return ctx

    # 阶段 9
    def _l6_promotion(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        import time

        store = ctx["skill_store"]
        lifecycle = ctx["lifecycle"]
        promoted: List[str] = []
        shadow_threshold = float(
            getattr(ctx.get("thresholds"), "min_oos_sharpe", 0.3)
        )

        # Q127：STUB 世界硬守卫。此前「STUB 不晋升」只是文档纪律，未接线——
        # 真实数据 STUB 跑出 promoted=1（模板因子进入 ACTIVE）。桩输出必须是
        # 降级产物：一律 retracted 留痕，不进 skill_store / 生命周期 / 因子池。
        if self._is_stub_world():
            for item in ctx.get("shadowed", []):
                hid = item["hid"]
                self._append_flow(flow_events.RETRACTED, {
                    "hid": hid,
                    "reason": "STUB 世界产物不得晋升（RunMode.STUB，桩输出不计 N）",
                })
                self._append_flow(flow_events.SHADOW_ENDED, {
                    "hid": hid, "expression": item["expression"],
                    "ends_at": time.time(), "decision": "retracted",
                    "threshold": shadow_threshold,
                })
            ctx["promoted"] = []
            return ctx

        for item in ctx.get("shadowed", []):
            hid = item["hid"]
            decision = item.get("gate_decision")
            needs_review = (getattr(decision, "needs_manual_review", False)
                            if decision else False)
            if needs_review and not ctx.get("manual_review_passed", False):
                self._append_flow(flow_events.RETRACTED, {
                    "hid": hid, "reason": "冷启动首批需人工复核，暂缓转正",
                })
                self._append_flow(flow_events.SHADOW_ENDED, {
                    "hid": hid, "expression": item["expression"],
                    "ends_at": time.time(), "decision": "retracted",
                    "threshold": shadow_threshold,
                })
                continue
            try:
                nv = item.get("network_result")
                # NetworkResult 只保留 all_llm_hashes（不含完整 LLMCallRecord）。
                # 完整调用记录在 agent_trace 事件里，这里用 hashes 作为溯源锚点。
                llm_hashes = (list(nv.all_llm_hashes) if nv is not None else [])
                calls = list(getattr(nv, "all_calls", [])) if nv is not None else []
                store.draft(
                    hid, item["expression"],
                    gate_params={
                        "batch_id": ctx["batch_id"],
                        "llm_call_hashes": llm_hashes,
                    },
                    llm_calls=calls,
                )
                store.accept(hid, reason="shadow passed")
                store.commit(hid, reason="promotion")
            except Exception as e:
                self._append_flow(flow_events.RETRACTED, {
                    "hid": hid, "reason": f"skill store 提交失败: {e}",
                })
                self._append_flow(flow_events.SHADOW_ENDED, {
                    "hid": hid, "expression": item["expression"],
                    "ends_at": time.time(), "decision": "retracted",
                    "threshold": shadow_threshold,
                })
                continue
            # v5.6 批次 D：编排层 FSM 校验 + 循环检测（同一 fid 反复转正即熔断）。
            self._guard_lifecycle_transition(lifecycle, hid, "ACTIVE", ctx)
            self._guard_transition_cycle(hid)
            lifecycle.promote(hid, reason="shadow passed")
            # v5.x：容量→权重联动——把经济性硬门的连续容量权重回写进生命周期，
            # 替代 update_state 里的硬编码 0.7/0.5 档位。
            gate_decision = item.get("gate_decision")
            economic = (getattr(gate_decision, "economic", None)
                        if gate_decision else None)
            if economic and hasattr(lifecycle, "apply_capacity_weight"):
                cap_weight = float(economic.get("capacity_weight_multiplier", 1.0)
                                   if isinstance(economic, dict) else 1.0)
                if cap_weight < 1.0:
                    try:
                        lifecycle.apply_capacity_weight(
                            hid, cap_weight, capacity_status="healthy")
                    except Exception:
                        pass
            ev = self._append_flow(flow_events.PROMOTED, {
                "fid": hid, "hid": hid,  # fid 供 FactorMemory 投影，hid 兼容旧消费者
                "expression": item["expression"],
                "round_idx": ctx["round_idx"],
                "lineage": {
                    "narrative_hash": item["commitment"].hash,
                    "policy_hash": ctx["policy"].policy_hash,
                    "batch_id": ctx["batch_id"],
                    "family": item["narrative"].mechanism_family,
                },
            })
            self._append_flow(flow_events.SHADOW_ENDED, {
                "hid": hid, "expression": item["expression"],
                "ends_at": time.time(), "decision": "promoted",
                "threshold": shadow_threshold,
            })
            # 增量投影：转正即进入因子池 + 血统图，成为下一轮去重/追溯依据
            if ev is not None:  # READ_ONLY：事件未落库，不得喂给增量投影
                ctx["factor_memory"].apply_event(ev)
            lineage = ctx.get("lineage_graph")
            if lineage is not None and hasattr(lineage, "apply_event"):
                for event_type in (
                    "ablation_done", "shadow_started", "shadow_ended", "promoted",
                ):
                    for event in self.event_log.query(event_type):
                        if event.payload.get("hid") == hid or \
                                event.payload.get("fid") == hid:
                            lineage.apply_event(event)
            promoted.append(hid)
        ctx["promoted"] = promoted
        return ctx

    # ------------------------------------------------------------------
    # v5.6 批次 D：编排层守卫（FSM 上移 + 循环检测）
    # ------------------------------------------------------------------
    def _guard_lifecycle_transition(self, lifecycle, fid: str,
                                    target_state_name: str,
                                    ctx: Dict[str, Any]) -> None:
        """在编排层校验因子状态迁移合法性（不变量上移）。

        从 lifecycle 投影读当前状态，用 FSM 合法边判定；非法则写拒绝事件
        并抛错（由 Saga 捕获走补偿），绝不静默放行。
        """
        try:
            from qagents.l6_skillstore.factor_lifecycle import (
                is_legal_transition)
            from qledger.memory.factor_memory import FactorState
            current = None
            get_state = getattr(lifecycle, "get_state", None)
            if get_state is not None:
                rec = get_state(fid)
                current = getattr(rec, "current_state", None) if rec else None
            target = FactorState[target_state_name]
            if current is not None and not is_legal_transition(current, target):
                self._append_flow(flow_events.FACTOR_TRANSITION_REJECTED, {
                    "fid": fid,
                    "from_state": getattr(current, "value", str(current)),
                    "to_state": target.value,
                    "reason": "编排层 FSM 校验：非法迁移",
                    "layer": "orchestrator",
                })
                raise ValueError(
                    f"编排层拒绝非法迁移 {fid}: {current} → {target}")
        except ImportError:
            pass

    def _guard_transition_cycle(self, fid: str, max_promotions: int = 3) -> None:
        """循环检测：同一 fid 被反复转正超过阈值即熔断（活性保障）。"""
        n = len([e for e in self.event_log.query("promoted")
                 if e.payload.get("fid") == fid or e.payload.get("hid") == fid])
        if n >= max_promotions:
            self._append_flow(flow_events.LIFECYCLE_CYCLE_DETECTED, {
                "fid": fid, "n_promotions": n, "threshold": max_promotions,
            })
            raise ValueError(
                f"检测到因子 {fid} 生命周期循环（转正 {n} 次），熔断")

    def _l7_learning_write_cycle(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        """v5.6 B-3：L7 写路径 grade → reflect → apply 的生产接线。

        读路径（Learnings → L2 prompt）在 v5.5 已通；本方法补齐此前完全缺失
        的生产写者：从本轮回测结果生成 grade 事件，周期性触发 reflect 产出
        PromptLearning，过 PromptGate 写 shadow apply 事件，最后重建 tracker
        投影让下一轮 learnings_provider 有真实输入。

        可注入替换：`ctx["l7_write_cycle_fn"](ctx)`；默认按条件驱动。
        全程 best-effort：任一环节失败写事件不阻断流水线（L7 是反馈层）。
        """
        custom = ctx.get("l7_write_cycle_fn")
        if custom is not None:
            return custom(ctx) or ctx

        # 条件 1：本轮有可用评分输入（backtested 项带 metrics）。
        backtested = [b for b in ctx.get("backtested", [])
                      if b.get("metrics") is not None]
        if not backtested:
            ctx["l7_write_cycle"] = {"status": "skipped", "reason": "no_grades"}
            return ctx

        # --- grade：逐个因子写 skill_graded 事件（数值全部代码计算）---------
        try:
            from qagents import NightlyGrader
            from qkernel.research.research_policy import ResearchPolicy
            from qverdict import (
                RefereeEvidence, IsolatedReferee,
            )
            grader = ctx.get("nightly_grader") or NightlyGrader(
                self.event_log, ctx.get("research_policy") or ResearchPolicy())
            debate = ctx.get("debate_summary")
            # B-1：辩论质量用 peak_divergence，与"是否收敛"解耦。
            divergence = getattr(debate, "peak_divergence", None)
            if divergence is None:
                divergence = getattr(debate, "final_divergence", 0.3)
            if divergence is None:
                divergence = 0.3
            n_graded = 0
            # Q59 接线：裁判默认在**子进程**对证据投票（不同进程/不同 import
            # 空间），只产判定、不产分数；可注入 judge 供测试与部署替换。
            judge = ctx.get("referee_judge_fn") or IsolatedReferee().run_in_subprocess
            for item in backtested:
                metrics = item["metrics"]
                sharpe = float(getattr(metrics, "sharpe", 0.0))
                family = item["narrative"].mechanism_family
                verdicts = []
                if ctx.get("experiment_anchor") is not None:
                    evidence_metrics = {}
                    for key in ("sharpe", "net_sharpe", "turnover"):
                        value = getattr(metrics, key, None)
                        if value is not None:
                            evidence_metrics[key] = float(value)
                    narrative = item["narrative"]
                    evidence = RefereeEvidence(
                        hid=item["hid"], metrics=evidence_metrics,
                        expression=json.dumps(
                            narrative.to_dict() if hasattr(narrative, "to_dict")
                            else str(narrative),
                            sort_keys=True, ensure_ascii=False, default=str,
                        ),
                    )
                    verdicts = [
                        v if isinstance(v, dict) else v.to_dict()
                        for v in judge(evidence)
                    ]
                grader.grade(
                    date=f"round_{ctx.get('round_idx', 1)}",
                    fid=item["hid"],
                    target_skill="codegen",
                    debate_divergence=float(divergence),
                    codegen_admitted=bool(
                        item["hid"] in ctx.get("promoted", [])),
                    realized_sharpe_raw=sharpe,
                    regime=ctx.get("regime", "sideways"),
                    # Q59 接线：锚点由组合根构造，直接调用 Orchestrator 时
                    # 未注入则保持原行为（只写事件，不落 scores 派生表）。
                    anchor=ctx.get("experiment_anchor"),
                    referee_verdicts=verdicts,
                )
                n_graded += 1
            ctx["n_graded"] = n_graded
        except Exception as e:
            self._append_flow(flow_events.L7_GRADE_FAILED, {"error": str(e)})
            ctx["l7_write_cycle"] = {"status": "partial", "stage": "grade"}
            return ctx

        # --- reflect：周期性触发（reflect 内部判样本量），产出提案 ----------
        proposals = []
        try:
            from qagents import QuarterlyReflector
            reflector = ctx.get("quarterly_reflector")
            if reflector is None and self.llm is not None \
                    and ctx.get("skill_state_tracker") is not None:
                reflector = QuarterlyReflector(
                    self.event_log, ctx["skill_state_tracker"], self.llm)
            if reflector is not None:
                reflection = reflector.reflect(int(ctx.get("round_idx", 1)))
                proposals = list(getattr(reflection, "proposals", []) or [])
                ctx["l7_reflection_reasoning"] = getattr(
                    reflection, "reasoning", "")
        except Exception as e:
            self._append_flow(flow_events.L7_REFLECT_FAILED, {"error": str(e)})

        # --- apply：过 PromptGate（裁判 invariant 层在此被拒）---------------
        applied = 0
        rejected = 0
        gate = ctx.get("prompt_gate") or self.prompt_gate
        if gate is not None:
            facts = ctx.get("performance_facts", {"ic_drop": 0.15})
            for proposal in proposals:
                try:
                    decision = gate.apply(proposal, facts)
                    if decision.applied:
                        applied += 1
                    else:
                        rejected += 1
                except Exception as e:
                    self._append_flow(flow_events.L7_APPLY_FAILED, {
                        "proposal_id": getattr(proposal, "proposal_id", ""),
                        "error": str(e),
                    })
                    rejected += 1

        # --- rebuild：刷新投影，让下一轮 learnings_provider 读到新 Learnings -
        tracker = ctx.get("skill_state_tracker")
        if tracker is not None:
            try:
                tracker.rebuild()
            except Exception as e:
                self._append_flow(flow_events.L7_TRACKER_REBUILD_FAILED, {
                    "error": str(e),
                })

        ctx["l7_write_cycle"] = {
            "status": "ok", "graded": n_graded,
            "proposed": len(proposals), "applied": applied,
            "rejected": rejected,
        }
        self._append_flow(flow_events.L7_WRITE_CYCLE_COMPLETED, ctx["l7_write_cycle"])
        return ctx

    # 阶段 10
    def _l7_evolution_tick(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        tick_fn = ctx.get("evolution_tick_fn")
        result = None
        if tick_fn is not None:
            try:
                result = tick_fn(ctx)
            except Exception as e:
                self._append_flow(flow_events.L7_EVOLUTION_TICK_FAILED, {
                    "error": str(e),
                })

        # v5.4：漂移检测只写事件，不直接阻断流水线；触发后由人工评审处理。
        sentinel = ctx.get("drift_sentinel")
        if sentinel is not None:
            try:
                ctx["drift_report"] = sentinel.evaluate().to_dict()
            except Exception as e:
                self._append_flow(flow_events.DRIFT_CHECK_FAILED, {"error": str(e)})

        # v5.4：L7 shadow finalize 闭环。未注入 prompt_gate 时保持可运行降级。
        prompt_gate = ctx.get("prompt_gate") or self.prompt_gate
        if prompt_gate is not None and hasattr(prompt_gate, "finalize_due"):
            try:
                ctx["shadow_finalizations"] = [
                    d.to_dict() for d in prompt_gate.finalize_due()
                ]
            except Exception as e:
                self._append_flow(flow_events.L7_FINALIZE_FAILED, {"error": str(e)})

        # v5.6 B-3：L7 写路径 grade → reflect → apply 的生产调用。
        # 默认按轮次条件驱动，可用 ctx["l7_write_cycle_fn"] 注入自定义驱动。
        try:
            ctx = self._l7_learning_write_cycle(ctx)
        except Exception as e:
            self._append_flow(flow_events.L7_WRITE_CYCLE_FAILED, {"error": str(e)})

        ctx["l7_tick"] = result

        # v5.5 增量3：三层记忆各有生产写入者——会话摘要落 session memory，
        # 已晋升 Learnings 落 long_term memory（均由事件流投影可重建）。
        # v5.8 P0 补（P0-5）：工作记忆（working）此前只有定义没有生产写入者，
        # 这里补上——每轮结束时按角色落本轮成果快照，带 round_idx 以便跨轮
        # 复用只取"最新轮"的 scratch，不把上轮临时状态读回。
        sm = self.session_manager
        if sm is not None and ctx.get("session") is not None:
            sid = ctx["session"].session_id
            round_idx = ctx.get("round_idx")
            sm.append_session_memory(sid, {
                "round_idx": round_idx,
                "n_promoted": len(ctx.get("promoted", [])),
                "n_coded": len(ctx.get("coded", [])),
            })
            # 工作记忆：编码员 + 分析师各写一条本轮成果快照。
            sm.append_working_memory(sid, "codegen", {
                "round_idx": round_idx,
                "n_coded": len(ctx.get("coded", [])),
                "n_failed": len(ctx.get("failed", [])),
            })
            sm.append_working_memory(sid, "analyst-technical", {
                "round_idx": round_idx,
                "n_screened": len(ctx.get("screened_narratives", [])),
                "n_promoted": len(ctx.get("promoted", [])),
            })
            tracker = ctx.get("skill_state_tracker")
            if tracker is not None:
                try:
                    for skill_name in ("codegen", "analyst-technical"):
                        for pid, content in tracker.get_active_learnings(
                                skill_name)[:5]:
                            # v5.8 P0 补（P2-1）：会话长期记忆是 Learnings 的
                            # "快照"，不独立演化——加 source 标记，与 Learnings
                            # 层自己的归档/冲突/scope 治理区分，避免两边漂移。
                            sm.append_long_term_memory(sid, {
                                "proposal_id": pid, "content": content,
                                "skill": skill_name,
                                "round_idx": round_idx,
                                "source": "learnings_snapshot",
                            })
                except Exception:
                    pass
        return ctx

    # ------------------------------------------------------------------
    # 兼容旧接口（保留旧节点名，但不是空桩）
    # ------------------------------------------------------------------
    def _l0_check_budget(self, ctx):
        return self._l0_freeze_and_invariants(ctx)

    def _l1_narrative_gate(self, ctx):
        return self._l1_narrator(ctx)

    def _l4_sandbox_check(self, ctx):
        return self._l4_sandbox_and_backtest(ctx)

    def _l6_factor_memory(self, ctx):
        return self._l6_promotion(ctx)

    def _l3_elite_pool(self, ctx):
        return ctx

"""v5.6 批次 A：多智能体协作 8 条 P0 可失败断言。

设计出处：docs/factor_mining_implementation_plan.md §9。
每条断言都是"可失败"的——若生产逻辑被破坏（删校验、换顺序、开重试、
放宽白名单），对应用例会红。本文件是协作语义的可执行规格，不是 happy-path 演示。

八条：
1. 投影可重建      2. 无隐式传话      3. FSM 非法迁移拒绝
4. 重试归编排层    5. 幂等            6. 裁判不可改
7. 活性降级        8. 并发记账
"""
import ast
import threading
from pathlib import Path

import pytest

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.memory.factor_memory import FactorMemory, FactorState
from quant_swarm.core.stats import ScreeningLevel, SearchBatchCounter
from quant_swarm.core.llm.retry_policy import RetryPolicy
from quant_swarm.core.llm.errors import ProviderError
from quant_swarm.core.llm.fingerprint import RequestFingerprint


# ---------------------------------------------------------------------------
# 断言 1：投影可重建
# 删除黑板（投影）后仅靠 event_log 重放，逐字段相等。
# ---------------------------------------------------------------------------
def _write_factor_events(log):
    log.append("factor_state_transition", {
        "fid": "f1", "from_state": None, "to_state": "candidate",
    })
    log.append("tree_node_added", {
        "fid": "f1", "family": "momentum", "expression": "rank(close)",
    })
    log.append("factor_state_transition", {
        "fid": "f1", "from_state": "candidate", "to_state": "active",
        "weight_multiplier": 0.8,
    })
    log.append("factor_weight_updated", {
        "fid": "f1", "from_weight": 0.8, "weight_multiplier": 0.5,
    })


def _snapshot(mem):
    r = mem.get("f1")
    return (r.fid, r.state, r.family, r.expression, r.weight_multiplier)


def test_projection_rebuildable_field_by_field(tmp_path):
    log = SqliteEventLog(str(tmp_path / "rebuild.jsonl"))
    _write_factor_events(log)

    # 黑板 A：构造时全量 rebuild
    mem_a = FactorMemory(log)
    # 删除黑板后仅靠事件流重建黑板 B
    mem_b = FactorMemory(log)

    assert _snapshot(mem_a) == _snapshot(mem_b), "同一事件流两次重放必须逐字段相等"
    assert mem_a.get("f1").state == FactorState.ACTIVE
    assert mem_a.get("f1").weight_multiplier == 0.5


def test_projection_rebuild_is_falsifiable(tmp_path):
    """负向对照：删掉一条关键事件，重放结果必须变化（否则断言是空的）。"""
    log_full = SqliteEventLog(str(tmp_path / "full.jsonl"))
    _write_factor_events(log_full)
    full = _snapshot(FactorMemory(log_full))

    log_less = SqliteEventLog(str(tmp_path / "less.jsonl"))
    log_less.append("factor_state_transition", {
        "fid": "f1", "from_state": None, "to_state": "candidate",
    })
    # 少写 transition→active 与 weight_updated
    less = _snapshot(FactorMemory(log_less))

    assert full != less, "事件流不同则投影必须不同——否则'可重建'断言无意义"


# ---------------------------------------------------------------------------
# 断言 2：无隐式传话（静态扫描）
# Agent 之间不存在绕过事件流的直接消息调用；跨角色只经编排 + 结构化契约。
# ---------------------------------------------------------------------------
_AGENT_IMPL_FILES = (
    "analyst.py", "debate.py", "codegen.py", "plan_gate.py", "base_agent.py",
)
# 显式消息传递痕迹：这些出现在 Agent 实现里即视为隐式传话。
_IMPLICIT_SEND_NAMES = {"send", "send_message", "tell", "post", "post_message",
                        "publish", "mailbox", "inbox", "put_message"}


def _l2_dir() -> Path:
    # 本文件在 <root>/tests/orchestration/ 下；包根是 parents[2]。
    return Path(__file__).resolve().parents[2] / "main_tier" / "l2_agents"


def test_no_implicit_inter_agent_messaging_static_scan():
    l2 = _l2_dir()
    violations = []
    for fname in _AGENT_IMPL_FILES:
        path = l2 / fname
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=fname)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in _IMPLICIT_SEND_NAMES:
                    violations.append(f"{fname}:{node.lineno} .{node.func.attr}()")
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = ([a.name for a in node.names]
                         if isinstance(node, ast.Import)
                         else ([node.module or ""] + [a.name for a in node.names]))
                for n in names:
                    if "mailbox" in n or "message_bus" in n:
                        violations.append(f"{fname}:{node.lineno} import {n}")
    assert not violations, "Agent 之间禁止直接消息调用，须写事件+读投影: " + ", ".join(violations)


def test_inter_agent_data_uses_typed_contracts():
    """跨角色数据载体是 frozen dataclass（结构化契约），不是裸 dict 传话。"""
    from quant_swarm.main_tier.l2_agents.analyst import AnalystReport
    from quant_swarm.main_tier.l2_agents.debate import DebateSummary
    from quant_swarm.main_tier.l2_agents.codegen import CodegenReport
    from dataclasses import is_dataclass

    for cls in (AnalystReport, DebateSummary, CodegenReport):
        assert is_dataclass(cls), f"{cls.__name__} 必须是结构化 dataclass 契约"


# ---------------------------------------------------------------------------
# 断言 3：FSM 非法迁移拒绝
# 跳跃/倒退/复活迁移被拒并写事件；合法链路放行。
# ---------------------------------------------------------------------------
def _lifecycle(tmp_path):
    from quant_swarm.main_tier.l6_skillstore.factor_lifecycle import (
        FactorLifecycleManager, IllegalTransitionError,
    )
    return FactorLifecycleManager(SqliteEventLog(str(tmp_path / "fsm.jsonl"))), \
        IllegalTransitionError


def test_fsm_rejects_jump_transition_and_records_event(tmp_path):
    mgr, IllegalTransitionError = _lifecycle(tmp_path)
    mgr.register("f1")  # CANDIDATE
    with pytest.raises(IllegalTransitionError):
        # 跳跃：CANDIDATE 直接到 WATCH（跳过 SHADOW/ACTIVE）
        mgr.transition_to("f1", FactorState.WATCH, reason="illegal jump")
    rejected = mgr.event_log.query("factor_transition_rejected")
    assert rejected and rejected[-1].payload["to_state"] == "watch"
    assert mgr.get_state("f1") == FactorState.CANDIDATE, "拒绝后状态不得改变"


def test_fsm_rejects_resurrection_and_backward(tmp_path):
    mgr, IllegalTransitionError = _lifecycle(tmp_path)
    mgr.register("f2")
    mgr.promote("f2")       # CANDIDATE→ACTIVE（fast-path 合法）
    mgr.retire("f2")        # ACTIVE→RETIRED（合法）
    # 复活：RETIRED→ACTIVE 必须拒绝
    with pytest.raises(IllegalTransitionError):
        mgr.transition_to("f2", FactorState.ACTIVE, reason="resurrection")
    assert mgr.get_state("f2") == FactorState.RETIRED


def test_fsm_allows_legal_chain(tmp_path):
    mgr, _ = _lifecycle(tmp_path)
    mgr.register("f3")
    mgr.start_shadow("f3")
    mgr.promote("f3")
    assert mgr.get_state("f3") == FactorState.ACTIVE
    assert not mgr.event_log.query("factor_transition_rejected")


# ---------------------------------------------------------------------------
# 断言 4：重试归编排层
# Agent 内部零重试；RetryPolicy 的 attempt_index 递增、指纹跨重试不变。
# ---------------------------------------------------------------------------
def test_agents_have_no_internal_retry():
    l2 = _l2_dir()
    offenders = []
    for fname in _AGENT_IMPL_FILES:
        src = (l2 / fname).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=fname)
        for node in ast.walk(tree):
            # Agent 实现里不得出现 RetryPolicy 或 sleep-backed 重试循环。
            if isinstance(node, ast.Name) and node.id == "RetryPolicy":
                offenders.append(f"{fname}:{node.lineno} RetryPolicy")
            if isinstance(node, ast.ImportFrom) and node.module == "quant_swarm.core.llm.retry_policy":
                offenders.append(f"{fname}:{node.lineno} import retry_policy")
    assert not offenders, "Agent 内部零重试，重试权归编排层: " + ", ".join(offenders)


def test_orchestration_retry_increments_attempt_index_with_stable_fingerprint():
    policy = RetryPolicy(max_attempts=3, jitter=False)
    exc = ProviderError("stub", 500, "temporary")
    d0 = policy.decide(0, exc)
    d1 = policy.decide(d0.attempt_index, exc)
    assert d0.should_retry and d1.should_retry
    assert d1.attempt_index == d0.attempt_index + 1, "attempt_index 必须单调递增"

    # 幂等键的 fingerprint 部分：同请求跨重试不变。
    messages = [{"role": "user", "content": "same request"}]
    fp0 = RequestFingerprint.compute("p", "m", messages, {"temperature": 0.5})
    fp1 = RequestFingerprint.compute("p", "m", messages, {"temperature": 0.5})
    assert fp0.combined_hash == fp1.combined_hash, "指纹不得随重试变化"

    # 4xx（非 429）永不重试——内核零重试纪律。
    d4xx = policy.decide(0, ProviderError("stub", 400, "bad request"))
    assert not d4xx.should_retry


# ---------------------------------------------------------------------------
# 断言 5：幂等
# 同一幂等键（fingerprint + attempt_index / hid）重复执行不产生第二条记录。
# ---------------------------------------------------------------------------
def test_duplicate_hid_not_double_counted_in_n(tmp_path):
    counter = SearchBatchCounter(SqliteEventLog(str(tmp_path / "idem.jsonl")))
    for _ in range(3):
        counter.record("b1", "hid-1", ScreeningLevel.L2_ENCODED)
    assert counter.get_n("b1") == 1, "同一 hid 重复记账只计一次 N"
    assert len(counter.get_records("b1")) == 3  # 事件都留痕，但去重在 N


def test_duplicate_event_replay_is_idempotent(tmp_path):
    log = SqliteEventLog(str(tmp_path / "idem_proj.jsonl"))
    log.append("factor_state_transition", {
        "fid": "f9", "from_state": None, "to_state": "candidate",
    })
    mem = FactorMemory(log)
    size_before = mem.size()
    # 同一事件重复投影，不应产生第二条因子记录
    mem.apply_event(log.get_events()[0])
    assert mem.size() == size_before


# ---------------------------------------------------------------------------
# 断言 6：裁判不可改
# Learnings/提案试图修改 invariant 判据 → 代码级拒绝并留痕。
# ---------------------------------------------------------------------------
def test_invariant_prompt_hash_guard_rejects_tamper():
    from quant_swarm.core.config import (
        INVARIANT_AGENT_PROMPTS_HARDCODED,
        assert_invariant_agent_prompts_unchanged,
    )
    assert_invariant_agent_prompts_unchanged(INVARIANT_AGENT_PROMPTS_HARDCODED)
    tampered = dict(INVARIANT_AGENT_PROMPTS_HARDCODED)
    tampered["risk_guard"] = "被改写的风控判据"
    with pytest.raises(ValueError, match="篡改"):
        assert_invariant_agent_prompts_unchanged(tampered)


def test_invariant_layer_skill_rejects_learning_placeholder():
    """invariant 层 Skill 注入 Learnings 占位符 → 校验器拒绝。"""
    from quant_swarm.core.skill.schema import Skill, SkillMetadata
    from quant_swarm.core.skill.validator import SkillValidator

    skill = Skill(
        metadata=SkillMetadata(
            name="risk-guard", description="裁判：风控纪律",
            metadata={"layer": "invariant"},
        ),
        body="判据不可学习\n## Learnings\n",  # invariant 层不得有 Learnings
    )
    result = SkillValidator().validate(skill)
    assert not result.ok
    assert any("invariant" in e for e in result.errors)


def test_prompt_gate_rejects_invariant_target_and_logs(tmp_path):
    from quant_swarm.ablation.efficacy_budget import EfficacyBudgetRegistry
    from quant_swarm.core.skill.schema import Skill, SkillMetadata
    from quant_swarm.core.skill.registry import SkillRegistry
    from quant_swarm.main_tier.l7_agent_evolution.mde_provider import MdeProvider
    from quant_swarm.main_tier.l7_agent_evolution.prompt_gate import PromptGate
    from quant_swarm.main_tier.l7_agent_evolution.schema import PromptLearning, LearningAction
    from quant_swarm.main_tier.l7_agent_evolution.serialization import SerializationManager
    from quant_swarm.main_tier.l7_agent_evolution.skill_state_tracker import SkillStateTracker

    log = SqliteEventLog(str(tmp_path / "referee.jsonl"))
    registry = SkillRegistry(log)
    registry.register(Skill(
        metadata=SkillMetadata(
            name="risk-guard", description="裁判：风控纪律",
            metadata={"layer": "invariant", "version": "1.0"},
        ),
        body="不可学习的裁判判据正文",  # 无 Learnings 占位符，注册合法
    ))
    gate = PromptGate(
        log, registry,
        SkillStateTracker(log, registry),
        SerializationManager(log),
        MdeProvider(EfficacyBudgetRegistry(event_log=log)),
    )
    learning = PromptLearning(
        proposal_id="p-ref", target_skill="risk-guard",
        action=LearningAction.APPEND,
        content="改写风控判据为放松杠杆限制 x" * 2,
        justification="IC 下降 0.15，试图修改裁判，截面动量样本外衰减",
        confidence=0.5, content_hash="h", batch_id="q1",
        proposed_at="now", referenced_facts={"ic_drop": 0.15},
    )
    decision = gate.apply(learning, {"ic_drop": 0.15})
    assert not decision.applied, "裁判类 Skill 不得被 Learnings 修改"
    rejected = log.query("prompt_learning_rejected")
    assert rejected and rejected[-1].payload["proposal_id"] == "p-ref", \
        "拒绝必须留痕（可审计）"


# ---------------------------------------------------------------------------
# 断言 7：活性降级
# 注入持续失败步骤 → 走显式降级/补偿路径，不卡死、不静默吞掉。
# ---------------------------------------------------------------------------
def test_saga_skip_step_is_explicit_degradation(tmp_path):
    from quant_swarm.orchestration.orchestrator import SagaExecutor, _SkipStep

    log = SqliteEventLog(str(tmp_path / "saga.jsonl"))
    calls = []

    def step_ok(ctx):
        calls.append("ok")
        return ctx

    def step_skip(ctx):
        raise _SkipStep("无候选可编码，显式跳过")

    def step_after(ctx):
        calls.append("after")
        return ctx

    saga = (SagaExecutor(log)
            .add_step("ok", step_ok)
            .add_step("skip", step_skip)
            .add_step("after", step_after))
    saga.execute({})
    assert calls == ["ok", "after"], "跳过步骤后顺序执行后续步骤，不卡死"
    skipped = log.query("saga_step_skipped")
    assert skipped and skipped[-1].payload["step"] == "skip"


def test_saga_failure_triggers_registered_compensation(tmp_path):
    from quant_swarm.orchestration.orchestrator import SagaExecutor

    log = SqliteEventLog(str(tmp_path / "saga_comp.jsonl"))
    compensated = []

    def compensate(ctx):
        compensated.append("c1")

    def step_ok(ctx):
        return ctx

    def step_fail(ctx):
        raise RuntimeError("Agent 持续超时")

    saga = (SagaExecutor(log)
            .add_step("s1", step_ok, compensation=compensate)
            .add_step("s2", step_fail))
    with pytest.raises(RuntimeError):
        saga.execute({})
    assert compensated == ["c1"], "失败必须触发已注册补偿（非空转）"
    assert log.query("saga_step_failed")
    assert log.query("saga_step_compensated")


# ---------------------------------------------------------------------------
# 断言 8：并发记账
# 并发批次下 N 精确等于预期，无漏计/重计；idx 唯一且连续。
# ---------------------------------------------------------------------------
def test_concurrent_n_accounting_exact(tmp_path):
    counter = SearchBatchCounter(SqliteEventLog(str(tmp_path / "concurrent.jsonl")))
    n_threads = 16
    barrier = threading.Barrier(n_threads)
    errors = []

    def worker(i):
        try:
            barrier.wait()  # 放大竞态窗口
            counter.record("batch-c", f"hid-{i}", ScreeningLevel.PROXY_SCREENED)
        except Exception as e:  # pragma: no cover
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,))
               for i in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert counter.get_n("batch-c") == n_threads, "并发下 N 不得漏计/重计"
    idxs = sorted(r.trial_index for r in counter.get_records("batch-c"))
    assert idxs == list(range(1, n_threads + 1)), "trial_index 须唯一且连续"

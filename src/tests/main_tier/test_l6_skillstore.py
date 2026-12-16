"""
L6 技能库测试。

1. 内容哈希含 LLM 记录
2. 状态机合法转移
3. 状态机非法转移被拒
4. 状态机幂等键防重复
5. 事件溯源投影可重建
6. 投影一致性校验
7. 快环只产 DRAFT
8. 慢环前向验证 + 盲样抽检
9. 盲样双向隔离
"""
import numpy as np
import pytest

from qagents.l6_skillstore.skill_store import SkillStore
from qagents.l6_skillstore.state_machine import SkillState, SkillStateMachine
from qagents.l6_skillstore.content_hash import compute_skill_hash, llm_calls_hash
from qagents.l6_skillstore.fast_loop import FastLoop
from qagents.l6_skillstore.slow_loop import SlowLoop
from qagents.l6_skillstore.blind_audit import BlindAuditor, SlowLoopResult
from qagents.l2_agents.llm_client import LLMCallRecord
from qledger.event_log import SqliteEventLog


def _make_llm_calls(n=2):
    return [
        LLMCallRecord(
            agent_role="analyst", model="stub", temperature=0.5,
            prompt=f"prompt_{i}", output=f"output_{i}",
            tokens_in=10, tokens_out=20, seed=42,
        ) for i in range(n)
    ]


def test_content_hash_includes_llm_calls():
    calls1 = _make_llm_calls(2)
    calls2 = _make_llm_calls(2)
    h1 = compute_skill_hash("ts_mean(returns, 20)", {"dsr": 0.95}, calls1)
    h2 = compute_skill_hash("ts_mean(returns, 20)", {"dsr": 0.95}, calls2)
    assert h1 == h2
    calls3 = [
        LLMCallRecord("analyst", "stub", 0.5, "different", "out",
                      10, 20, seed=42),
    ]
    h3 = compute_skill_hash("ts_mean(returns, 20)", {"dsr": 0.95}, calls3)
    assert h3 != h1


def test_state_machine_valid():
    sm = SkillStateMachine()
    sm.transition("f1", SkillState.ACCEPTED, "test")
    sm.transition("f1", SkillState.COMMITTED, "上线")
    assert sm.get_state("f1") == SkillState.COMMITTED


def test_state_machine_invalid():
    sm = SkillStateMachine()
    sm.transition("f1", SkillState.ACCEPTED, "test")
    sm.transition("f1", SkillState.COMMITTED, "上线")
    with pytest.raises(ValueError):
        sm.transition("f1", SkillState.REJECTED, "不应该")

    sm2 = SkillStateMachine()
    with pytest.raises(ValueError):
        sm2.transition("f2", SkillState.COMMITTED, "跳步")


def test_state_machine_idempotent():
    sm = SkillStateMachine()
    t1 = sm.transition("f1", SkillState.ACCEPTED, "test")
    t2 = sm.transition("f1", SkillState.ACCEPTED, "test")
    assert t1.idempotency_key == t2.idempotency_key
    assert len(sm.get_history("f1")) == 1


def test_event_sourcing_rebuild(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    store = SkillStore(event_log=log)
    calls = _make_llm_calls(2)
    store.draft("f1", "ts_mean(returns, 20)", {"dsr": 0.95}, calls)
    store.accept("f1", "ok")

    from qagents.l6_skillstore.event_sourcing import SkillProjector
    projector = SkillProjector(log)
    projector.rebuild()
    p = projector.get("f1")
    assert p is not None
    assert p.state == SkillState.ACCEPTED


def test_projection_consistency(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    store = SkillStore(event_log=log)
    calls = _make_llm_calls(2)
    store.draft("f1", "code1", {}, calls)
    store.draft("f2", "code2", {}, calls)
    store.accept("f1", "ok")
    store.reject("f2", "bad")
    assert not store.verify_consistency()


def test_fast_loop_produces_draft_only(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    store = SkillStore(event_log=log)
    fast = FastLoop(store)

    from qagents.l5_vag.result import GateDecision
    from qagents.l3_evolution.factor import Factor

    factors = [
        Factor("f1", "momentum", "ts_mean(returns, 20)", 2,
               sharpe=0.5, marginal_gain=0.1),
        Factor("f2", "value", "1/pe_ratio", 2,
               sharpe=0.4, marginal_gain=0.05),
    ]
    decisions = [
        GateDecision(admitted=True, fid="f1"),
        GateDecision(admitted=True, fid="f2"),
    ]
    calls = {"f1": _make_llm_calls(2), "f2": _make_llm_calls(2)}
    result = fast.run_round(factors, decisions, calls, {"dsr": 0.95})
    assert len(result.drafted_fids) == 2
    drafts = store.projector.get_by_state(SkillState.DRAFT)
    assert len(drafts) == 2
    assert not store.get_accepted()
    assert not store.get_committed()


def test_slow_loop_audit(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    store = SkillStore(event_log=log)
    calls = _make_llm_calls(2)
    for i in range(20):
        store.draft(f"f{i}", f"code_{i}", {}, calls)

    auditor = BlindAuditor(audit_ratio=0.10, min_audit=5, ci_threshold=0.3)
    slow = SlowLoop(store, auditor)

    rng = np.random.default_rng(42)
    forward_returns = {}
    for i in range(20):
        if i < 10:
            forward_returns[f"f{i}"] = rng.normal(0.002, 0.01, 252)
        else:
            forward_returns[f"f{i}"] = rng.normal(-0.002, 0.01, 252)

    result = slow.run_round(forward_returns, use_audit=True)
    assert result.n_drafts == 20
    assert result.n_forward_tested == 20
    assert result.audit_result is not None
    assert result.audit_result.n_audited == 5


def test_blind_audit_anonymity():
    auditor = BlindAuditor(auditor_seed=999)
    fids = [f"f{i}" for i in range(10)]
    anon = auditor._anonymize(fids)
    for fid, aid in anon.items():
        assert aid != fid
        assert aid.startswith("audit_")
    anon2 = auditor._anonymize(fids)
    assert anon == anon2


def test_blind_audit_isolated_seed():
    auditor1 = BlindAuditor(auditor_seed=999)
    auditor2 = BlindAuditor(auditor_seed=42)
    fids = [f"f{i}" for i in range(10)]
    assert auditor1._anonymize(fids) != auditor2._anonymize(fids)
"""Q85 三组件写口 C 类 Effect 接线的可失败断言。

对每个组件验证三态：
- off（replay_context=None）：事件零 _effect（默认零行为变更）；
- RESUME 首跑：写口事件带 _effect（kind=STATE_WRITE）；
- 同 run_id 恢复（refold state 后）命中：不再 append 业务事件（只 EFFECT_REPLAYED），
  且内存投影推进正常（FSM 无 rebuild，必须靠执行推进）。
负向对照：READ_ONLY 未命中抛停且零 append。
"""
from __future__ import annotations

import pytest

from quant_swarm.core import events as flow_events
from quant_swarm.core.effect import (
    READ_ONLY, RESUME, ExecutionState, StateWriteReplayContext,
    StateWriteReplayStop, read_effect,
)
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.session.manager import SessionManager
from quant_swarm.core.memory.factor_memory import FactorState
from quant_swarm.main_tier.l6_skillstore.factor_lifecycle import (
    FactorLifecycleManager,
)
from quant_swarm.main_tier.l6_skillstore.skill_store import SkillStore


def _ctx(log, mode=RESUME, run_id="r1"):
    return StateWriteReplayContext(
        run_id=run_id,
        state=ExecutionState.from_events(log.get_events(), run_id),
        mode=mode,
    )


def _count(log, etype):
    return len(log.query(etype))


# ------------------------------------------------------------------
# FSM：FactorLifecycleManager（无 rebuild，命中保留内存推进、抑制 append）
# ------------------------------------------------------------------
def test_fsm_off_mode_no_effect(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.db"))
    mgr = FactorLifecycleManager(log)  # 默认无 context
    mgr.register("h1")
    mgr.start_shadow("h1")
    mgr.promote("h1")
    effects = [e for e in log.get_events() if read_effect(e.payload)]
    assert effects == []  # 零行为变更


def test_fsm_resume_records_effect(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.db"))
    mgr = FactorLifecycleManager(log, replay_context=_ctx(log))
    mgr.register("h1")
    mgr.start_shadow("h1", started_at="t1", threshold=0.3)
    trans = log.query(flow_events.FACTOR_STATE_TRANSITION)
    assert len(trans) == 2  # register + start_shadow
    for ev in trans:
        eff = read_effect(ev.payload)
        assert eff and eff["kind"] == "STATE_WRITE"
        assert eff["replayed"] is False
    # 描述字段不进键：register(CANDIDATE) 与 shadow(SHADOW) 键不同
    keys = {read_effect(e.payload)["effect_key"] for e in trans}
    assert len(keys) == 2


def test_fsm_resume_hit_skips_append_but_advances_memory(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.db"))
    mgr = FactorLifecycleManager(log, replay_context=_ctx(log))
    mgr.register("h1")
    mgr.start_shadow("h1")
    before = _count(log, flow_events.FACTOR_STATE_TRANSITION)
    assert mgr.get_state("h1") == FactorState.SHADOW

    # 恢复：新 manager + refold state
    mgr2 = FactorLifecycleManager(log, replay_context=_ctx(log))
    mgr2.register("h1")
    mgr2.start_shadow("h1")
    after = _count(log, flow_events.FACTOR_STATE_TRANSITION)
    assert after == before  # 业务事件零新增
    assert mgr2.get_state("h1") == FactorState.SHADOW  # 内存推进正常
    assert _count(log, flow_events.EFFECT_REPLAYED) >= 1


def test_fsm_read_only_miss_zero_append(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.db"))
    mgr = FactorLifecycleManager(log, replay_context=_ctx(log, mode=READ_ONLY))
    with pytest.raises(StateWriteReplayStop):
        mgr.register("h1")
    assert _count(log, flow_events.FACTOR_STATE_TRANSITION) == 0


# ------------------------------------------------------------------
# SkillStore（有 rebuild + 状态机幂等，命中抑制 append、内存推进无害）
# ------------------------------------------------------------------
def test_skill_off_mode_no_effect(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.db"))
    store = SkillStore(log)
    store.draft("h1", "code", {"batch_id": "b1"}, [])
    store.accept("h1")
    store.commit("h1")
    assert [e for e in log.get_events() if read_effect(e.payload)] == []


def test_skill_resume_hit_skips_duplicate_append(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.db"))
    store = SkillStore(log, replay_context=_ctx(log))
    store.draft("h1", "code", {"batch_id": "b1"}, [])
    store.accept("h1", reason="shadow passed")
    store.commit("h1", reason="promotion")
    before = _count(log, flow_events.SKILL_COMMITTED)

    store2 = SkillStore(log, replay_context=_ctx(log))
    store2.draft("h1", "code", {"batch_id": "b1"}, [])
    store2.accept("h1", reason="shadow passed")
    store2.commit("h1", reason="promotion")
    assert _count(log, flow_events.SKILL_COMMITTED) == before
    assert _count(log, flow_events.EFFECT_REPLAYED) >= 1


def test_skill_resume_append_carries_effect(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.db"))
    store = SkillStore(log, replay_context=_ctx(log))
    store.draft("h1", "code", {"batch_id": "b1"}, [])
    ev = log.query(flow_events.SKILL_DRAFT)[0]
    eff = read_effect(ev.payload)
    assert eff and eff["kind"] == "STATE_WRITE" and not eff["replayed"]


# ------------------------------------------------------------------
# SessionManager 三层记忆（有 rebuild，命中抑制 append+apply）
# ------------------------------------------------------------------
def _session(log):
    from quant_swarm.core.session.manager import SessionManager
    sm = SessionManager(log)
    sm.create_session("s1", "u1", "test")
    return sm


def test_memory_off_mode_no_effect(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.db"))
    sm = _session(log)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sm.append_session_memory("s1", {"round_idx": 1, "n": 2})
        sm.append_working_memory("s1", "codegen", {"round_idx": 1, "n": 3})
    assert [e for e in log.get_events() if read_effect(e.payload)] == []


def test_memory_resume_hit_skips_duplicate(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.db"))
    ctx = _ctx(log)
    sm = SessionManager(log, replay_context=ctx)
    sm.create_session("s1", "u1", "test")
    item = {"round_idx": 1, "n_promoted": 2}
    sm.append_session_memory("s1", item)
    before = _count(log, flow_events.MEMORY_RECORDED)

    ctx2 = _ctx(log)
    sm2 = SessionManager(log, replay_context=ctx2)
    sm2.append_session_memory("s1", item)
    assert _count(log, flow_events.MEMORY_RECORDED) == before
    assert _count(log, flow_events.EFFECT_REPLAYED) >= 1


def test_memory_item_hash_distinguishes_rounds(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.db"))
    ctx = _ctx(log)
    sm = SessionManager(log, replay_context=ctx)
    sm.create_session("s1", "u1", "test")
    sm.append_session_memory("s1", {"round_idx": 1})
    sm.append_session_memory("s1", {"round_idx": 2})
    # 两轮不同 round_idx → 两个键不同 → 都落盘（不撞唯一索引）
    assert _count(log, flow_events.MEMORY_RECORDED) == 2
    keys = [read_effect(e.payload)["effect_key"]
            for e in log.query(flow_events.MEMORY_RECORDED)]
    assert len(set(keys)) == 2


def test_memory_stat_fields_do_not_change_key(tmp_path):
    """Q85 e2e 纠偏回归：统计值变（恢复读回不记账）仍须命中，不重复 append。"""
    log = SqliteEventLog(str(tmp_path / "e.db"))
    sm = SessionManager(log, replay_context=_ctx(log))
    sm.create_session("s1", "u1", "test")
    sm.append_session_memory("s1", {"round_idx": 1, "n_promoted": 9, "n_coded": 9})
    before = _count(log, flow_events.MEMORY_RECORDED)

    # 恢复路径：同一 round_idx，统计值变（N 读回为 0）
    sm2 = SessionManager(log, replay_context=_ctx(log))
    sm2.append_session_memory("s1", {"round_idx": 1, "n_promoted": 0, "n_coded": 0})
    assert _count(log, flow_events.MEMORY_RECORDED) == before  # 零新增
    assert _count(log, flow_events.EFFECT_REPLAYED) >= 1


def test_memory_read_only_miss_zero_append(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.db"))
    ctx = _ctx(log, mode=READ_ONLY)
    sm = SessionManager(log, replay_context=ctx)
    sm.create_session("s1", "u1", "test")
    with pytest.raises(StateWriteReplayStop):
        sm.append_session_memory("s1", {"round_idx": 1})
    assert _count(log, flow_events.MEMORY_RECORDED) == 0


# ------------------------------------------------------------------
# 聚合下传
# ------------------------------------------------------------------
def test_replay_contexts_state_write_shares_state():
    from quant_swarm.core.effect import ReplayContexts
    rc = ReplayContexts.from_events([], "r1", None, mode=RESUME)
    sw = rc.state_write_context
    assert sw.state is rc.state
    assert sw.run_id == rc.run_id and sw.mode == rc.mode
    assert sw.state is rc.llm_context.state is rc.trial_context.state \
        is rc.tool_context.state

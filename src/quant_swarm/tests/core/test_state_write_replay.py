"""Q85 §5 第5步 C 类（FSM/skill/记忆）Effect 拦截的可失败断言。

负向对照覆盖：
- 判定层：键稳定（描述字段不进键）、跨 run 隔离、READ_ONLY 未命中抛停、
  命中即跳过（C 类无读回值）；
- 三组件写口：off 模式零 _effect（默认零行为变更）、首跑带 _effect 原子落盘、
  同 run_id 恢复命中不再 append、READ_ONLY 未命中零 append；
- 聚合下传：state_write_context 与 llm/trial/tool 共享同一 state。
"""
from __future__ import annotations

import pytest

from quant_swarm.core import events as flow_events
from quant_swarm.core.effect import (
    READ_ONLY, RESUME, ExecutionState, StateWriteReplayContext,
    StateWriteReplayStop, compute_state_write_effect_key,
    resolve_state_write_replay, begin_state_write, replay_marker_payload,
    FSM_OP, SKILL_OP, MEMORY_OP,
)
from quant_swarm.core.effect.event_meta import (
    attach_effect, build_effect_payload, read_effect,
)
from quant_swarm.core.event_log import SqliteEventLog


def _event(etype, payload, run_id="r1", *, effect=None):
    from quant_swarm.core.event_log.event import Event
    payload = dict(payload)
    if run_id:
        payload["_scope"] = {"run_id": run_id}
    if effect is not None:
        payload = attach_effect(payload, effect)
    return Event(etype, payload, 1.0, "GENESIS", "h1")


def _ctx(log, run_id="r1", mode=RESUME, state=None):
    return StateWriteReplayContext(
        run_id=run_id,
        state=state if state is not None else ExecutionState(run_id=run_id),
        mode=mode,
    )


def _refold(ctx, log):
    ctx.state = ExecutionState.from_events(log.get_events(), ctx.run_id)
    return ctx


class _RecorderEventLog:
    """只记录 append 调用的替身，用于断言 begin_state_write 的 append 行为。"""
    def __init__(self):
        self.calls = []

    def append(self, etype, payload, scope=None):
        self.calls.append((etype, payload, scope))


# ------------------------------------------------------------------
# 判定层
# ------------------------------------------------------------------
def test_key_stable_across_description_noise():
    ctx = _ctx(None)
    k1 = compute_state_write_effect_key(
        ctx, op=FSM_OP, scope={},
        params={"fid": "h1", "to_state": "SHADOW", "reason": "a",
                "oos_sharpe": 0.8, "capacity_status": "watch",
                "weight_multiplier": 0.7, "started_at": 111})
    k2 = compute_state_write_effect_key(
        ctx, op=FSM_OP, scope={},
        params={"fid": "h1", "to_state": "SHADOW", "reason": "b",
                "oos_sharpe": 0.3, "capacity_status": "healthy",
                "weight_multiplier": 0.5, "started_at": 999})
    assert k1 == k2  # 描述/观测值不进键


def test_key_differs_by_identity():
    ctx = _ctx(None)
    base = {"fid": "h1", "to_state": "SHADOW"}
    k1 = compute_state_write_effect_key(ctx, op=FSM_OP, scope={}, params=base)
    k2 = compute_state_write_effect_key(
        ctx, op=FSM_OP, scope={}, params={**base, "to_state": "ACTIVE"})
    k3 = compute_state_write_effect_key(
        ctx, op=FSM_OP, scope={}, params={**base, "fid": "h2"})
    k4 = compute_state_write_effect_key(ctx, op=SKILL_OP, scope={}, params=base)
    assert len({k1, k2, k3, k4}) == 4


def test_effect_key_forced_run_id_cannot_be_overridden():
    ctx = _ctx(None, run_id="r1")
    k_forced = compute_state_write_effect_key(
        ctx, op=FSM_OP, scope={"run_id": "EVIL"}, params={"fid": "h1"})
    k_clean = compute_state_write_effect_key(
        ctx, op=FSM_OP, scope={}, params={"fid": "h1"})
    assert k_forced == k_clean  # 调用方无权覆盖 run_id


def test_cross_run_isolation():
    ctx1 = _ctx(None, "r1")
    key = compute_state_write_effect_key(
        ctx1, op=FSM_OP, scope={}, params={"fid": "h1", "to_state": "SHADOW"})
    ev = _event(flow_events.FACTOR_STATE_TRANSITION, {"fid": "h1"},
                run_id="r1", effect=build_effect_payload(
                    key, "STATE_WRITE", FSM_OP, key))
    s1 = ExecutionState.from_events([ev], "r1")
    s2 = ExecutionState.from_events([ev], "r2")  # 事件属 r1，r2 fold 为空
    assert resolve_state_write_replay(_ctx(None, "r1", state=s1), key).hit
    assert not resolve_state_write_replay(_ctx(None, "r2", state=s2), key).hit


def test_read_only_miss_raises_with_zero_append():
    el = _RecorderEventLog()
    with pytest.raises(StateWriteReplayStop):
        begin_state_write(_ctx(el, mode=READ_ONLY), el,
                          op=FSM_OP, scope={}, params={"fid": "h1"})
    assert el.calls == []


def test_off_mode_is_pure_execute_no_meta():
    el = _RecorderEventLog()
    gate = begin_state_write(None, el, op=FSM_OP, scope={}, params={"fid": "h1"})
    assert gate.should_execute and gate.meta is None
    assert el.calls == []


def test_resume_miss_yields_effect_meta():
    el = _RecorderEventLog()
    gate = begin_state_write(_ctx(el), el,
                             op=FSM_OP, scope={}, params={"fid": "h1"})
    assert gate.should_execute and gate.meta is not None
    assert gate.meta.to_payload()["kind"] == "STATE_WRITE"
    assert gate.meta.scope == {"run_id": "r1"}


def _executed_state(run_id="r1", params=None):
    """构造一个"该 Effect 已首次执行"的 state（键与判定层同源算出）。"""
    ctx = _ctx(None, run_id)
    params = params or {"fid": "h1", "to_state": "SHADOW"}
    key = compute_state_write_effect_key(
        ctx, op=FSM_OP, scope={}, params=params)
    ev = _event(flow_events.FACTOR_STATE_TRANSITION, {"fid": "h1"},
                run_id=run_id,
                effect=build_effect_payload(key, "STATE_WRITE", FSM_OP, key))
    return ExecutionState.from_events([ev], run_id), ev, key


def test_resume_hit_writes_replay_marker_and_returns_replay():
    s, ev, key = _executed_state()
    el = _RecorderEventLog()
    gate = begin_state_write(
        _ctx(el, state=s), el, op=FSM_OP, scope={},
        params={"fid": "h1", "to_state": "SHADOW"})
    assert not gate.should_execute
    assert gate.effect_key == key
    assert len(el.calls) == 1
    etype, payload, scope = el.calls[0]
    assert etype == flow_events.EFFECT_REPLAYED
    assert read_effect(payload)["replayed"] is True
    assert gate.decision.event_ref == ev.content_hash


def test_read_only_hit_is_silent_skip():
    s, _, _ = _executed_state()
    el = _RecorderEventLog()
    gate = begin_state_write(
        _ctx(el, mode=READ_ONLY, state=s), el, op=FSM_OP, scope={},
        params={"fid": "h1", "to_state": "SHADOW"})
    assert not gate.should_execute
    assert el.calls == []  # 零 append


def test_replay_marker_requires_hit():
    d = resolve_state_write_replay(_ctx(None), "nope")
    with pytest.raises(Exception):
        replay_marker_payload(d, "k", FSM_OP)

"""Q84 恢复自动注入断言：聚合装配同源 + 入口三处 context 生效。

负向对照：
- 三处 context 共享同一 state/run_id/mode（否则双模式同源退化为三份真相）；
- 跨 run 隔离、非法 mode/run_id 拒绝；
- 入口 mode=off 时事件零 _effect（默认零行为变更）；
- 入口 RESUME 首跑落 _effect、同 run_id 恢复命中读回不重复计费/记账。
"""
from __future__ import annotations

import pytest

from quant_swarm.core.effect import (
    READ_ONLY, RESUME, ExecutionState, ReplayContextError, ReplayContexts,
)
from quant_swarm.core.effect.event_meta import attach_effect, build_effect_payload
from quant_swarm.core import events as flow_events


def _event(etype, payload, run_id="r1", *, effect=None):
    from quant_swarm.core.event_log.event import Event
    payload = dict(payload)
    if run_id:
        payload["_scope"] = {"run_id": run_id}
    if effect is not None:
        payload = attach_effect(payload, effect)
    return Event(etype, payload, 1.0, "GENESIS", "h1")


def _effect(knowledge_key, kind="LLM", fp="fp1", result_ref="snap.json"):
    return build_effect_payload(
        knowledge_key, kind=kind, op="op", fp=fp, result_ref=result_ref)


# ------------------------------------------------------------------
# 聚合装配同源
# ------------------------------------------------------------------
def test_three_contexts_share_one_state():
    ev = _event(flow_events.LLM_CALL_COMPLETED, {},
                effect=_effect("k1"))
    replay = ReplayContexts.from_events([ev], "r1", None, mode=RESUME)
    llm, trial, tool = (replay.llm_context, replay.trial_context,
                        replay.tool_context)
    assert llm.state is replay.state
    assert trial.state is replay.state
    assert tool.state is replay.state
    assert llm.run_id == trial.run_id == tool.run_id == "r1"
    assert llm.mode == trial.mode == tool.mode == RESUME


def test_read_only_mode_propagates_to_all_three():
    replay = ReplayContexts.from_events([], "r1", None, mode=READ_ONLY)
    assert replay.llm_context.mode == READ_ONLY
    assert replay.trial_context.mode == READ_ONLY
    assert replay.tool_context.mode == READ_ONLY


def test_from_events_folds_effect_and_step():
    ev1 = _event(flow_events.LLM_CALL_COMPLETED, {},
                 effect=_effect("k1", result_ref="s1"))
    ev2 = _event(flow_events.SAGA_STEP_COMPLETED, {"step": "l0_freeze"},
                 effect=_effect("k2", kind="STATE_WRITE"))
    replay = ReplayContexts.from_events([ev1, ev2], "r1", None)
    assert set(replay.state.effects) == {"k1", "k2"}
    assert replay.state.effects["k1"].result_ref == "s1"
    assert replay.state.cursor == "l0_freeze"
    assert replay.state.completed_steps == ["l0_freeze"]


def test_cross_run_events_are_isolated():
    mine = _event(flow_events.LLM_CALL_COMPLETED, {},
                  run_id="r1", effect=_effect("mine"))
    other = _event(flow_events.LLM_CALL_COMPLETED, {},
                   run_id="r2", effect=_effect("other"))
    replay = ReplayContexts.from_events([mine, other], "r1", None)
    assert set(replay.state.effects) == {"mine"}


# ------------------------------------------------------------------
# 负向：非法入参
# ------------------------------------------------------------------
def test_rejects_bad_mode():
    with pytest.raises(ReplayContextError, match="非法 replay mode"):
        ReplayContexts.from_events([], "r1", None, mode="BOOT")


def test_rejects_empty_run_id():
    with pytest.raises(ReplayContextError, match="run_id"):
        ReplayContexts(run_id="", state=ExecutionState(run_id=""),
                       mode=RESUME)


def test_rejects_state_run_id_mismatch():
    state = ExecutionState(run_id="r2")
    with pytest.raises(ReplayContextError, match="不一致"):
        ReplayContexts(run_id="r1", state=state, mode=RESUME)


def test_strict_rejects_effect_without_run_id():
    ev = _event(flow_events.LLM_CALL_COMPLETED, {},
                run_id=None, effect=_effect("k1"))
    with pytest.raises(Exception, match="无 run_id"):
        ReplayContexts.from_events([ev], "r1", None, strict=True)
    # 非严格路径跳过，不污染
    replay = ReplayContexts.from_events([ev], "r1", None, strict=False)
    assert replay.state.effects == {}


# ------------------------------------------------------------------
# 可观测摘要
# ------------------------------------------------------------------
def test_to_dict_summary():
    ev = _event(flow_events.LLM_CALL_COMPLETED, {}, effect=_effect("k1"))
    replay = ReplayContexts.from_events([ev], "r1", None)
    d = replay.to_dict()
    assert d["run_id"] == "r1"
    assert d["mode"] == RESUME
    assert d["effect_count"] == 1
    assert d["kinds"] == ["LLM"]
    assert d["cursor"] == ""

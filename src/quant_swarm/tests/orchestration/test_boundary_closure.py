"""Q87 两项边界闭合的可失败断言 + 负向对照。

1. SAGA_STEP_* / 编排审计事件：带 run_id scope；READ_ONLY 全量零 append；
   ExecutionState 的进度/补偿栈 fold 从此拿到本 run 的步骤事实。
2. FACTOR_WEIGHT_UPDATED：不进 Effect 索引（无稳定身份），但 READ_ONLY 下
   由统一写口抑制 append；RESUME/off 保持原事件形状（负向对照）。
"""
from __future__ import annotations

import inspect

import pytest

from quant_swarm.core import events as flow_events
from quant_swarm.core.effect import (
    DETACHED_PREFIX, READ_ONLY, RESUME, ReadOnlyEventLog,
)
from quant_swarm.core.effect.recovery import ReplayContexts
from quant_swarm.core.effect.state import ExecutionState
from quant_swarm.core.effect.state_replay import StateWriteReplayContext
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.main_tier.l6_skillstore.factor_lifecycle import (
    FactorLifecycleManager, FactorLifecycleRecord, FactorState,
)
# Q90 G3：模块级 monkeypatch 必须打在真相源上；旧路径现为只读转发 shim。
from qorchestrator import orchestrator as orch_mod
from quant_swarm.orchestration.orchestrator import Orchestrator, SagaExecutor


def test_saga_step_events_carry_run_scope(tmp_path):
    """正向：注入 run_id 后 SAGA_STEP_* 带 per-run scope。"""
    log = SqliteEventLog(str(tmp_path / "scope.db"))
    saga = SagaExecutor(log, run_id="r1")
    saga.add_step("l0", lambda ctx: ctx, no_compensation=True)
    saga.execute({})
    events = log.get_events()
    assert events and all(e.scope.get("run_id") == "r1" for e in events)
    assert {e.event_type for e in events} == {
        flow_events.SAGA_STEP_STARTED, flow_events.SAGA_STEP_COMPLETED,
    }


def test_no_run_id_keeps_legacy_event_shape(tmp_path):
    """负向对照：不注入 run_id 时事件无 _scope，零行为变更。"""
    log = SqliteEventLog(str(tmp_path / "legacy.db"))
    saga = SagaExecutor(log)
    saga.add_step("l0", lambda ctx: ctx, no_compensation=True)
    saga.execute({})
    assert all("_scope" not in e.payload for e in log.get_events())


def test_read_only_suppresses_all_saga_events_including_compensation(tmp_path):
    """正向：READ_ONLY 下步骤/失败/补偿事件全部零 append。"""
    log = SqliteEventLog(str(tmp_path / "ro.db"))
    saga = SagaExecutor(log, run_id="r1", replay_mode=READ_ONLY)

    def _boom(ctx):
        raise RuntimeError("boom")

    saga.add_step("l0", lambda ctx: ctx, compensation=lambda ctx: None)
    saga.add_step("l1", _boom, no_compensation=True)
    with pytest.raises(RuntimeError, match="boom"):
        saga.execute({})
    assert log.get_events() == [], "READ_ONLY 不得写任何编排审计事件"


def test_resume_failure_does_append_compensation_events(tmp_path):
    """负向对照：RESUME 下失败/补偿事件照常落库（Q87 不是全局禁写）。"""
    log = SqliteEventLog(str(tmp_path / "resume.db"))
    saga = SagaExecutor(log, run_id="r1", replay_mode=RESUME)

    def _boom(ctx):
        raise RuntimeError("boom")

    saga.add_step("l0", lambda ctx: ctx, compensation=lambda ctx: None)
    saga.add_step("l1", _boom, no_compensation=True)
    with pytest.raises(RuntimeError, match="boom"):
        saga.execute({})
    types = {e.event_type for e in log.get_events()}
    assert flow_events.SAGA_STEP_COMPENSATED in types
    assert flow_events.SAGA_STEP_FAILED in types


def test_scoped_step_events_fold_into_execution_state(tmp_path):
    """正向：带 scope 的步骤事件终于能进 progress/补偿栈；跨 run 隔离。"""
    log = SqliteEventLog(str(tmp_path / "fold.db"))
    log.append(flow_events.SAGA_STEP_COMPLETED, {"step": "l0"},
               scope={"run_id": "r1"})
    log.append(flow_events.SAGA_STEP_COMPLETED, {"step": "l9"},
               scope={"run_id": "r2"})
    state = ExecutionState.from_events(list(log.get_events()), "r1")
    assert state.completed_steps == ["l0"]
    assert state.compensation_stack == ["l0"]
    assert state.cursor == "l0"


def test_orchestrator_wires_run_id_and_mode_into_saga(monkeypatch):
    """接线断言：Orchestrator 把 ReplayContexts 的 run_id/mode 传给 SagaExecutor。"""
    captured = {}

    class _SpySaga:
        def __init__(self, event_log, degradation=None, *, run_id=None,
                     replay_mode=None):
            captured.update(run_id=run_id, replay_mode=replay_mode)

        def add_step(self, *a, **kw):
            return self

        def assert_compensation_declared(self):
            return None

        def execute(self, ctx):
            return ctx

    monkeypatch.setattr(orch_mod, "SagaExecutor", _SpySaga)
    log = SqliteEventLog(":memory:")
    replay = ReplayContexts.from_events([], "r77", log, mode=READ_ONLY)
    orch = Orchestrator(event_log=log, replay_contexts=replay)
    orch.run_research_cycle("s1", {"round_idx": 1})
    assert captured == {"run_id": "r77", "replay_mode": READ_ONLY}


def test_orchestrator_flow_append_is_silent_in_read_only(monkeypatch):
    """负向对照：off 模式编排事件照常 append；READ_ONLY 为零。"""
    log = SqliteEventLog(":memory:")
    orch = Orchestrator(event_log=log)
    orch._append_flow(flow_events.SAGA_STEP_COMPLETED, {"step": "l0"})
    assert len(log.get_events()) == 1

    ro_log = SqliteEventLog(":memory:")
    replay = ReplayContexts.from_events([], "r1", ro_log, mode=READ_ONLY)
    ro = Orchestrator(event_log=ro_log, replay_contexts=replay)
    assert ro._append_flow(flow_events.SAGA_STEP_COMPLETED, {"step": "l0"}) is None
    assert ro_log.get_events() == []


def test_flow_append_merges_business_scope_with_run_id(tmp_path):
    """回归守卫：带业务 scope 的调用点（session_memory 探针）不得因写口替换
    而 TypeError 被吞——业务 scope 与 run_id 必须并存。"""
    log = SqliteEventLog(str(tmp_path / "merge.db"))
    replay = ReplayContexts.from_events([], "r77", log, mode=RESUME)
    orch = Orchestrator(event_log=log, replay_contexts=replay)
    orch._append_flow(flow_events.SESSION_MEMORY_INJECTED,
                      {"session_id": "s1"},
                      scope={"session_id": "s1", "user_id": "u1"})
    ev = log.get_events()[0]
    assert ev.scope["session_id"] == "s1"
    assert ev.scope["user_id"] == "u1"
    assert ev.scope["run_id"] == "r77"


def test_both_append_flow_signatures_accept_scope():
    """静态守卫：SagaExecutor / Orchestrator 两处写口都保留 scope 形参，
    防止将来再全局替换时把带 scope 的调用点静默改坏。"""
    for cls in (SagaExecutor, Orchestrator):
        params = inspect.signature(cls._append_flow).parameters
        assert "scope" in params, f"{cls.__name__}._append_flow 丢失 scope 形参"


def _weight_ctx(mode: str, log) -> StateWriteReplayContext:
    return StateWriteReplayContext(
        run_id="r1", state=ExecutionState(run_id="r1"), mode=mode,
    )


def _manager_with_weight(log, mode=None) -> FactorLifecycleManager:
    ctx = _weight_ctx(mode, log) if mode else None
    mgr = FactorLifecycleManager(log, replay_context=ctx)
    mgr._states["h1"] = FactorLifecycleRecord(
        fid="h1", current_state=FactorState.CANDIDATE, previous_state=None,
        state_since=0.0, oos_sharpe=0.0, oos_ic=0.0,
        capacity_status="healthy", weight_multiplier=1.0,
        reason="test", history=[])
    return mgr


def _weight_events(log):
    return [e for e in log.get_events()
            if e.event_type == flow_events.FACTOR_WEIGHT_UPDATED]


def test_weight_update_appends_in_off_and_resume(tmp_path):
    """负向对照：off / RESUME 仍写 FACTOR_WEIGHT_UPDATED（零行为变更）。"""
    for mode in (None, RESUME):
        log = SqliteEventLog(str(tmp_path / f"{mode}.db"))
        _manager_with_weight(log, mode).apply_capacity_weight("h1", 0.5)
        assert len(_weight_events(log)) == 1


def test_weight_update_is_suppressed_in_read_only(tmp_path):
    """正向：READ_ONLY 下纯降权事件零 append，不伪造 Effect 键。"""
    log = SqliteEventLog(str(tmp_path / "ro_weight.db"))
    mgr = _manager_with_weight(log, READ_ONLY)
    mgr.apply_capacity_weight("h1", 0.5)
    assert _weight_events(log) == []
    assert mgr.get_weight_multiplier("h1") == 0.5, "内存投影仍可推进，事件流零写入"


def test_update_state_without_weight_change_emits_no_weight_event(tmp_path):
    """负向对照：普通状态更新（未传权重）不写降权事件，边界不被误伤。"""
    log = SqliteEventLog(str(tmp_path / "transition.db"))
    _manager_with_weight(log).update_state(
        "h1", oos_sharpe=0.2, oos_ic=0.01)
    assert _weight_events(log) == []


def test_read_only_mode_constant_is_used_not_raw_string():
    """静态守卫：边界判定使用共享常量，防止裸字符串漂移。"""
    src = inspect.getsource(FactorLifecycleManager._emit_weight_update)
    assert "READ_ONLY" in src


def test_read_only_event_log_is_a_write_barrier(tmp_path):
    """写屏障：append 返回 detached Event 且不落库；读路径委托真实事实源。"""
    log = SqliteEventLog(str(tmp_path / "barrier.db"))
    barrier = ReadOnlyEventLog(log)
    ev = barrier.append(flow_events.SAGA_STEP_STARTED, {"step": "l0"},
                        scope={"run_id": "r1"})
    assert ev.content_hash.startswith(DETACHED_PREFIX)
    assert ev.payload["_scope"]["run_id"] == "r1"
    assert log.get_events() == [], "detached 事件绝不写入事实源"
    assert barrier.get_events() == [], "读路径委托，不伪造历史事件"
    assert barrier.delegate is log

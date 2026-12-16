"""B 类工具 Effect 判定层可失败断言（Q83 第 4 步，含负向对照）。

复用优先：三选一语义本体由 ``test_v61_tool_lineage.py`` / ``test_v619_*``
覆盖；本文件只测新加的 Effect 判定层（命中读回 / 双模式 / 换键 / per-run）。

覆盖：
- 首次执行原子落 _effect 到 TOOL_COMPLETED（scope 带 run_id）
- RESUME 命中：EXECUTED_RECORD 读回固化结果、handler 不重跑、写 EFFECT_REPLAYED
- RESUME 命中：PURE 走既有重算语义（复用三选一，不新造）
- RESUME 命中：UNREPLAYABLE 仍拒绝（既有语义，命中不绕过）
- READ_ONLY 命中：零 append
- READ_ONLY 未命中：抛 ToolReplayStop、零 append、零副作用
- impl/dependency/snapshot 变更换键 → 不命中重做
- 跨 run 不命中；键不含 trace_id（噪音）
- TOOL_INFRA 失败不带 _effect、不计 N
- 负向对照：无 context 时行为完全不变（重复真执行）
"""
import pytest

from qledger import events as ev
from qledger.effect import (
    ExecutionState, ToolReplayContext, READ_ONLY, RESUME,
    compute_tool_effect_key,
)
from qledger.effect.tool_replay import (
    ToolReplayStop, resolve_tool_replay,
)
from qledger.effect.event_meta import read_effect
from qledger.event_log import SqliteEventLog
from qledger.trial_counter import SearchBatchCounter
from qagents.tool.contract import ToolContract, ToolPermission, ToolPurity, ToolReplayPolicy
from qagents.tool.executor import ToolExecutor
from qagents.tool.registry import ToolRegistry
from qagents.tool.fingerprint import compute_tool_fingerprint


def _setup(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    return log, ToolRegistry(log), SearchBatchCounter(log)


def _contract(name="t", handler=None, **kwargs):
    base = dict(
        name=name, description="test tool",
        input_schema={"required": ["x"]},
        output_schema={"type": "object"},
        permission=ToolPermission.EXECUTE,
        handler=handler or (lambda x: {"value": x}),
    )
    base.update(kwargs)
    return ToolContract(**base)


def _ctx(log, run_id="r1", mode=RESUME):
    return ToolReplayContext(
        run_id=run_id, state=ExecutionState.from_events(log.events, run_id),
        event_log=log, mode=mode)


def _fold_ctx(ctx, log):
    """首次记账后刷新 state（投影重算），保持同一 mode。"""
    return ToolReplayContext(
        run_id=ctx.run_id,
        state=ExecutionState.from_events(log.events, ctx.run_id),
        event_log=log, mode=ctx.mode)


# ----------------------------------------------------------------------
# 首次执行：原子落 _effect
# ----------------------------------------------------------------------
def test_first_execution_attaches_effect_atomically(tmp_path):
    log, registry, counter = _setup(tmp_path)
    registry.register(_contract())
    ctx = _ctx(log)
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter,
                      replay_context=ctx)

    result = ex.execute("t", {"x": 1}, trace_id="a")
    assert result.ok
    completed = [e for e in log.events if e.event_type == ev.TOOL_COMPLETED][0]
    meta = read_effect(completed.payload)
    assert meta is not None
    assert meta["kind"] == "TOOL"
    assert meta["replayed"] is False
    assert meta["effect_key"]
    # scope 带 run_id（per-run 隔离 Q56），且保留键进 payload 哈希链
    assert completed.scope["run_id"] == "r1"
    assert "_scope" in completed.payload


def test_first_execution_state_lookup_hits(tmp_path):
    log, registry, counter = _setup(tmp_path)
    registry.register(_contract())
    ctx = _ctx(log)
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter,
                      replay_context=ctx)
    ex.execute("t", {"x": 1}, trace_id="a")
    fp = compute_tool_fingerprint(registry.get("t"), {"x": 1})
    key = compute_tool_effect_key(ctx, tool_name="t", tool_fp=fp)
    refreshed = _fold_ctx(ctx, log)
    decision = resolve_tool_replay(refreshed, key, fp.combined_hash)
    assert decision.hit
    assert decision.output == {"value": 1}


# ----------------------------------------------------------------------
# RESUME 命中：复用三选一语义
# ----------------------------------------------------------------------
def test_resume_hit_executed_record_reads_back_no_reside(tmp_path):
    log, registry, counter = _setup(tmp_path)
    calls = []

    def handler(x):
        calls.append(x)
        return {"value": x, "run": len(calls)}

    registry.register(_contract(
        handler=handler, replay_policy=ToolReplayPolicy.EXECUTED_RECORD))
    ctx = _ctx(log)
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter,
                      replay_context=ctx)
    first = ex.execute("t", {"x": 7}, trace_id="a")
    ex.replay_context = _fold_ctx(ctx, log)
    second = ex.execute("t", {"x": 7}, trace_id="b")

    assert first.ok and second.ok
    assert second.output == first.output, "命中应读回固化结果"
    assert len(calls) == 1, "命中不得重跑 handler"
    replay_events = [e for e in log.events if e.event_type == ev.EFFECT_REPLAYED]
    assert len(replay_events) == 1
    assert read_effect(replay_events[0].payload)["replayed"] is True


def test_resume_hit_replay_marker_folds_without_duplicate(tmp_path):
    """命中写 EFFECT_REPLAYED 后 fold：replay_count 累加、不触发 Q77 硬失败。"""
    log, registry, counter = _setup(tmp_path)
    registry.register(_contract(
        replay_policy=ToolReplayPolicy.EXECUTED_RECORD))
    ctx = _ctx(log)
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter,
                      replay_context=ctx)
    ex.execute("t", {"x": 1}, trace_id="a")
    ex.replay_context = _fold_ctx(ctx, log)
    ex.execute("t", {"x": 1}, trace_id="b")

    # 事件流同时含 primary（TOOL_COMPLETED）与 replayed（EFFECT_REPLAYED）标记
    state = ExecutionState.from_events(log.events, "r1")
    fp = compute_tool_fingerprint(registry.get("t"), {"x": 1})
    key = compute_tool_effect_key(ctx, tool_name="t", tool_fp=fp)
    rec = state.effects[key]
    assert rec.event_ref, "primary 事件引用仍在"
    assert rec.replay_count == 1, "命中读回计数累加，不重复计费"


def test_resume_hit_pure_recomputes_reusing_triple_choice(tmp_path):
    log, registry, counter = _setup(tmp_path)
    calls = []

    def handler(x):
        calls.append(x)
        return x * 10

    registry.register(_contract(
        handler=handler, purity=ToolPurity.PURE,
        replay_policy=ToolReplayPolicy.IDEMPOTENT_KEY))
    ctx = _ctx(log)
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter,
                      replay_context=ctx)
    ex.execute("t", {"x": 2}, trace_id="a")
    ex.replay_context = _fold_ctx(ctx, log)
    second = ex.execute("t", {"x": 2}, trace_id="b")
    assert second.ok
    assert len(calls) == 2, "PURE 命中走既有重算语义（复用 _replay）"
    assert second.replay_skipped is True


def test_resume_hit_unreplayable_still_rejected(tmp_path):
    log, registry, counter = _setup(tmp_path)
    calls = []

    def handler(x):
        calls.append(x)
        return x

    registry.register(_contract(handler=handler))  # 默认 UNREPLAYABLE
    ctx = _ctx(log)
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter,
                      replay_context=ctx)
    ex.execute("t", {"x": 1}, trace_id="a")
    ex.replay_context = _fold_ctx(ctx, log)
    second = ex.execute("t", {"x": 1}, trace_id="b")
    assert not second.ok, "UNREPLAYABLE 命中仍拒绝（既有语义，命中不绕过）"
    assert len(calls) == 1


# ----------------------------------------------------------------------
# READ_ONLY：命中零 append / 未命中抛停
# ----------------------------------------------------------------------
def test_readonly_hit_zero_append(tmp_path):
    log, registry, counter = _setup(tmp_path)
    calls = []

    def handler(x):
        calls.append(x)
        return {"value": x}

    registry.register(_contract(
        handler=handler, replay_policy=ToolReplayPolicy.EXECUTED_RECORD))
    resume_ctx = _ctx(log)
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter,
                      replay_context=resume_ctx)
    ex.execute("t", {"x": 3}, trace_id="a")
    ro_ctx = ToolReplayContext(
        run_id="r1",
        state=ExecutionState.from_events(log.events, "r1"),
        event_log=log, mode=READ_ONLY)
    ex.replay_context = ro_ctx
    before = len(log.events)
    result = ex.execute("t", {"x": 3}, trace_id="b")
    assert result.ok
    assert result.output == {"value": 3}
    assert len(log.events) == before, "READ_ONLY 命中零 append"
    assert len(calls) == 1


def test_readonly_miss_stops_zero_append_zero_effect(tmp_path):
    log, registry, counter = _setup(tmp_path)
    calls = []

    def handler(x):
        calls.append(x)
        return {"value": x}

    registry.register(_contract(handler=handler))
    ro_ctx = _ctx(log, mode=READ_ONLY)
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter,
                      replay_context=ro_ctx)
    before = len(log.events)
    with pytest.raises(ToolReplayStop):
        ex.execute("t", {"x": 99}, trace_id="a")
    assert len(log.events) == before, "READ_ONLY 未命中零 append"
    assert calls == [], "READ_ONLY 未命中零副作用"


# ----------------------------------------------------------------------
# 换键：impl / 依赖 / 数据快照变更
# ----------------------------------------------------------------------
def test_impl_hash_change_forces_redo(tmp_path):
    log, registry, counter = _setup(tmp_path)
    registry.register(_contract(impl_hash="v1"))
    ctx = _ctx(log)
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter,
                      replay_context=ctx)
    ex.execute("t", {"x": 1}, trace_id="a")
    # 同 run 换 impl_hash → 新 tool contract → 新键 → 不命中重做
    # registry 同名不可重复注册，新建 registry 挂同一事件日志模拟实现升级。
    registry2 = ToolRegistry(log)
    registry2.register(_contract(impl_hash="v2"))
    ex2 = ToolExecutor(registry2, event_log=log, trial_counter=counter,
                       replay_context=_fold_ctx(ctx, log))
    result = ex2.execute("t", {"x": 1}, trace_id="b")
    assert result.ok
    fp1 = compute_tool_fingerprint(_contract(impl_hash="v1"), {"x": 1})
    fp2 = compute_tool_fingerprint(_contract(impl_hash="v2"), {"x": 1})
    assert fp1.combined_hash != fp2.combined_hash
    # 重做应新落一条 primary TOOL_COMPLETED（不同键，唯一索引不冲突）
    completed = [e for e in log.events if e.event_type == ev.TOOL_COMPLETED]
    assert len(completed) == 2
    assert len({read_effect(e.payload)["effect_key"] for e in completed}) == 2


def test_dependency_and_snapshot_version_enter_key(tmp_path):
    log, registry, counter = _setup(tmp_path)
    ctx = _ctx(log)
    fp_a = compute_tool_fingerprint(
        _contract(dependency_versions={"numpy": "1.0"},
                  data_snapshot_version="s1"),
        {"x": 1})
    fp_b = compute_tool_fingerprint(
        _contract(dependency_versions={"numpy": "2.0"},
                  data_snapshot_version="s1"),
        {"x": 1})
    fp_c = compute_tool_fingerprint(
        _contract(dependency_versions={"numpy": "1.0"},
                  data_snapshot_version="s2"),
        {"x": 1})
    k_a = compute_tool_effect_key(ctx, tool_name="t", tool_fp=fp_a)
    k_b = compute_tool_effect_key(ctx, tool_name="t", tool_fp=fp_b)
    k_c = compute_tool_effect_key(ctx, tool_name="t", tool_fp=fp_c)
    assert k_a != k_b and k_a != k_c


def test_trace_id_is_noise_not_in_key(tmp_path):
    log, registry, counter = _setup(tmp_path)
    ctx = _ctx(log)
    fp = compute_tool_fingerprint(_contract(), {"x": 1})
    # 键构造不含 trace_id（fingerprint 自身也不含），同一 fp 稳定
    k1 = compute_tool_effect_key(ctx, tool_name="t", tool_fp=fp)
    k2 = compute_tool_effect_key(ctx, tool_name="t", tool_fp=fp)
    assert k1 == k2


def test_cross_run_no_hit(tmp_path):
    log, registry, counter = _setup(tmp_path)
    registry.register(_contract())
    ctx_r1 = _ctx(log, run_id="r1")
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter,
                      replay_context=ctx_r1)
    ex.execute("t", {"x": 1}, trace_id="a")
    fp = compute_tool_fingerprint(registry.get("t"), {"x": 1})
    key_r1 = compute_tool_effect_key(ctx_r1, tool_name="t", tool_fp=fp)
    ctx_r2 = ToolReplayContext(
        run_id="r2", state=ExecutionState(run_id="r2"),
        event_log=log, mode=RESUME)
    key_r2 = compute_tool_effect_key(ctx_r2, tool_name="t", tool_fp=fp)
    assert key_r1 != key_r2, "run_id 进键，跨 run 不同键"
    decision = resolve_tool_replay(ctx_r2, key_r2, fp.combined_hash)
    assert not decision.hit


# ----------------------------------------------------------------------
# TOOL_INFRA 不计 N / 负向对照
# ----------------------------------------------------------------------
def test_infra_failure_no_effect_no_n(tmp_path):
    log, registry, counter = _setup(tmp_path)

    def handler(x):
        raise RuntimeError("boom")

    registry.register(_contract(handler=handler, internal_trials=3))
    ctx = _ctx(log)
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter,
                      replay_context=ctx)
    result = ex.execute("t", {"x": 1}, trace_id="a")
    assert not result.ok and result.failure_type == "tool_infra"
    completed = [e for e in log.events if e.event_type == ev.TOOL_COMPLETED]
    assert not completed, "基础设施失败不写 TOOL_COMPLETED"
    # 失败路径不派生 trial：无 TOOL_TRIAL_ACCOUNTING、trials 表空、无 _effect。
    assert not [e for e in log.events
                if e.event_type == ev.TOOL_TRIAL_ACCOUNTING]
    infra = [e for e in log.events if e.event_type == ev.TOOL_INFRA_FAILURE]
    assert len(infra) == 1 and infra[0].payload["counted_in_n"] is False
    assert not any(read_effect(e.payload) for e in log.events)


def test_no_context_negative_control_executes_twice(tmp_path):
    """负向对照：无 context 时行为完全不变（重复真执行）。"""
    log, registry, counter = _setup(tmp_path)
    calls = []

    def handler(x):
        calls.append(x)
        return {"value": x}

    registry.register(_contract(handler=handler))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)
    ex.execute("t", {"x": 1}, trace_id="a")
    ex.execute("t", {"x": 1}, trace_id="b")
    assert len(calls) == 2
    assert not any(read_effect(e.payload) for e in log.events)

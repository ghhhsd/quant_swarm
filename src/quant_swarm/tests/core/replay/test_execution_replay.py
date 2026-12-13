"""Q61 effect 级执行日志 + 只读重建 可失败断言（含负向对照）。"""
from __future__ import annotations

import pytest

from quant_swarm.core import events as ev
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.replay import (
    ExecutionState, ExecutionJournal, JournalRebuilder,
    canonical_fp, step_key,
)


def _events(log):
    return log.get_events()


# ----------------------------------------------------------------------
# 1. ExecutionJournal：命中读回 / 未命中执行 / 指纹校验 / run 隔离
# ----------------------------------------------------------------------
def test_journal_first_call_executes_and_snapshots(tmp_event_log):
    """首调执行 action 并落 STARTED+SNAPSHOT 两条带 scope 事件。"""
    j = ExecutionJournal(tmp_event_log, run_id="run-1")
    calls = []
    result, replayed = j.call("entry", "step_a", {"x": 1},
                              lambda: (calls.append(1) or {"v": 42}))
    assert result == {"v": 42}
    assert replayed is False
    assert len(calls) == 1
    types = [e.event_type for e in _events(tmp_event_log)]
    assert types == [ev.EXEC_STEP_STARTED, ev.EXEC_STEP_SNAPSHOT]
    assert all(e.scope.get("run_id") == "run-1" for e in _events(tmp_event_log))


def test_journal_second_call_reads_back_without_action(tmp_event_log):
    """同 key 再调：读回快照、不重做 action（LLM response 场景的核心断言）。"""
    j = ExecutionJournal(tmp_event_log, run_id="run-1")
    calls = []
    j.call("entry", "step_a", {"x": 1},
           lambda: (calls.append(1) or {"v": 42}))
    # 全新 journal（模拟进程重启，state 从事件流重建）
    j2 = ExecutionJournal(tmp_event_log, run_id="run-1")
    result, replayed = j2.call("entry", "step_a", {"x": 1},
                               lambda: (calls.append(2) or {"v": 999}))
    assert replayed is True
    assert result == {"v": 42}
    assert calls == [1], "命中读回时 action 绝不能重做"
    assert _events(tmp_event_log)[-1].event_type == ev.EXEC_STEP_REPLAYED


def test_journal_different_inputs_do_not_collide(tmp_event_log):
    """内容寻址键：输入不同 → 不命中，重新执行。"""
    j = ExecutionJournal(tmp_event_log, run_id="run-1")
    j.call("entry", "step_a", {"x": 1}, lambda: {"v": 1})
    result, replayed = j.call("entry", "step_a", {"x": 2}, lambda: {"v": 2})
    assert replayed is False and result == {"v": 2}


def test_journal_cross_run_isolated(tmp_event_log):
    """跨 run_id 不命中——防止不同窗口/口径串线（Q39 纪律）。"""
    j1 = ExecutionJournal(tmp_event_log, run_id="run-A")
    j1.call("entry", "step_a", {"x": 1}, lambda: {"v": "A"})
    j2 = ExecutionJournal(tmp_event_log, run_id="run-B")
    result, replayed = j2.call("entry", "step_a", {"x": 1}, lambda: {"v": "B"})
    assert replayed is False and result == {"v": "B"}


def test_journal_rejects_tampered_output_fp(tmp_event_log):
    """负向对照：篡改落盘快照 output_fp → 读回显式拒绝，不静默接受脏结果。"""
    from quant_swarm.core.event_log.event import Event

    j = ExecutionJournal(tmp_event_log, run_id="run-1")
    j.call("entry", "step_a", {"x": 1}, lambda: {"v": 42})

    # 篡改事件流里 SNAPSHOT 的 output_fp（模拟事实源被写坏）
    tampered = []
    for e in tmp_event_log.get_events():
        if e.event_type == ev.EXEC_STEP_SNAPSHOT:
            payload = dict(e.payload)
            payload["output_fp"] = "tampered"
            tampered.append(Event(e.event_type, payload, e.timestamp,
                                  e.prev_hash, e.content_hash))
        else:
            tampered.append(e)

    class _TamperedSource:
        def get_events(self):
            return tampered

        def append(self, *a, **k):
            raise AssertionError("校验失败路径不应再写事件")

    with pytest.raises(ValueError, match="output_fp 校验失败"):
        ExecutionJournal(_TamperedSource(), run_id="run-1").call(
            "entry", "step_a", {"x": 1}, lambda: {"v": 42})


def test_journal_rejects_non_serializable_result(tmp_event_log):
    """负向对照：不可 JSON 序列化结果 → 显式拒绝，不静默丢弃。"""
    j = ExecutionJournal(tmp_event_log, run_id="run-1")
    with pytest.raises(TypeError, match="JSON 可序列化"):
        j.call("entry", "step_a", {"x": 1}, lambda: object())


# ----------------------------------------------------------------------
# 2. ExecutionState：Projection 协议 / checkpoint 对账 / 增量 fold
# ----------------------------------------------------------------------
def test_execution_state_export_restore_roundtrip(tmp_event_log):
    """Projection 三方法：export → restore → 状态一致。"""
    j = ExecutionJournal(tmp_event_log, run_id="run-1")
    j.call("entry", "step_a", {"x": 1}, lambda: {"v": 42})
    state = ExecutionState.from_events(_events(tmp_event_log), run_id="run-1")
    dumped = state.export_state()
    restored = ExecutionState()
    restored.restore_state(dumped)
    assert restored.export_state() == dumped


def test_execution_state_restore_rejects_version_mismatch():
    """负向对照：版本不符显式拒绝。"""
    with pytest.raises(ValueError, match="版本不符"):
        ExecutionState().restore_state({"version": 999})


def test_execution_state_folds_cursor_and_progress(tmp_event_log):
    """fold 出游标与进度摘要（只读重建直接展示）。"""
    j = ExecutionJournal(tmp_event_log, run_id="run-1")
    j.call("entry", "step_a", {"x": 1}, lambda: {"v": 42})
    state = ExecutionState.from_events(_events(tmp_event_log), run_id="run-1")
    assert state.cursor == step_key("entry", "step_a", {"x": 1})
    assert state.progress["step_a"] == {"v": 42}
    assert state.has(state.cursor)


def test_checkpoint_accelerates_fold_and_rejects_drift(tmp_event_log):
    """checkpoint 可直接装 ExecutionState：对账通过增量回放，位点漂移显式拒绝。"""
    from quant_swarm.core.event_log import CheckpointError

    j = ExecutionJournal(tmp_event_log, run_id="run-1")
    j.call("entry", "step_a", {"x": 1}, lambda: {"v": 42})
    # 调用方负责把投影 fold 到当前位点（checkpoint 只存这个状态 + 位点）
    seq_before = len(_events(tmp_event_log))
    state = ExecutionState.from_events(_events(tmp_event_log), run_id="run-1")
    cp = tmp_event_log.create_checkpoint("exec-1", {"execution": state})
    # create_checkpoint 自己会 append 一条 CHECKPOINT_CREATED，位点钉在写入前
    assert cp.last_seq == seq_before

    # 再写一个 effect → checkpoint 之后有增量
    j.call("entry", "step_b", {"x": 2}, lambda: {"v": 43})
    restored = ExecutionState(run_id="run-1")
    tmp_event_log.restore_checkpoint("exec-1", {"execution": restored})
    assert restored.has(step_key("entry", "step_a", {"x": 1}))
    assert restored.has(step_key("entry", "step_b", {"x": 2})), \
        "对账通过后只回放增量，两个 effect 都应可见"

    # 负向对照：篡改位点哈希 → 对账失败并留痕 CHECKPOINT_REJECTED
    raw = tmp_event_log.checkpoint_store.load("exec-1")
    bad = type(raw)(raw.version, raw.last_seq, "tampered-hash",
                    raw.created_at, dict(raw.projections), raw.source_path)
    tmp_event_log.checkpoint_store.save("exec-bad", bad)
    with pytest.raises(CheckpointError, match="链哈希不匹配"):
        tmp_event_log.restore_checkpoint("exec-bad", {"execution": ExecutionState()})
    assert any(e.event_type == ev.CHECKPOINT_REJECTED
               for e in _events(tmp_event_log))


# ----------------------------------------------------------------------
# 3. JournalRebuilder：只读零副作用 + 句柄负向对照
# ----------------------------------------------------------------------
class _ReadOnlyWrapper:
    """测试用只读句柄：满足 ReadOnlyEventLog 协议，但没有 append。"""
    def __init__(self, events):
        self._events = events

    def get_events(self):
        return list(self._events)

    def query(self, *args, **kwargs):
        return list(self._events)


def test_rebuilder_read_only_zero_side_effect(tmp_event_log):
    """只读重建不改事件流条数、不写任何事件。"""
    j = ExecutionJournal(tmp_event_log, run_id="run-1")
    j.call("entry", "step_a", {"x": 1}, lambda: {"v": 42})
    before = len(_events(tmp_event_log))
    rebuilder = JournalRebuilder(_ReadOnlyWrapper(_events(tmp_event_log)),
                                 run_id="run-1")
    report = rebuilder.report()
    assert report["tool_results"]["step_a"] == {"v": 42}
    assert report["cursor"] == step_key("entry", "step_a", {"x": 1})
    assert len(_events(tmp_event_log)) == before, "只读重建绝不能写事实源"


def test_journal_rebuilder_matches_event_stream_truth(tmp_event_log):
    """纪律 D：JournalRebuilder.rebuild() 结果 == 事件流真相（append 顺序 fold）。"""
    j = ExecutionJournal(tmp_event_log, run_id="run-truth")
    j.call("entry", "step_a", {"x": 1}, lambda: {"v": 1})
    j.call("entry", "step_b", {"x": 2}, lambda: {"v": 2})
    source = _ReadOnlyWrapper(_events(tmp_event_log))
    rebuilt = JournalRebuilder(source, run_id="run-truth").rebuild()
    # 真相 = 逐条 apply_event fold 出的结果
    truth = ExecutionState(run_id="run-truth")
    for e in _events(tmp_event_log):
        truth.apply_event(e)
    assert rebuilt.export_state() == truth.export_state()
    assert rebuilt.has(step_key("entry", "step_a", {"x": 1}))
    assert rebuilt.has(step_key("entry", "step_b", {"x": 2}))


def test_rebuilder_rejects_writable_handle(tmp_event_log):
    """负向对照：传入带 append 的句柄 → 类型层拒绝（结构性零副作用）。"""
    with pytest.raises(TypeError, match="append"):
        JournalRebuilder(tmp_event_log, run_id="run-1")


def test_rebuilder_context_from_research_mode(fused_panel, tmp_event_log):
    """只读重建能还原 RESEARCH_MODE_ENTERED 的身份上下文。"""
    from quant_panel import ResearchMode
    from quant_swarm.core.run_identity import RunIdentity
    from quant_swarm.orchestration.run_min_kernel import run_min_kernel

    ident = RunIdentity.create(ResearchMode.FORMAL, run_id="run-ctx",
                               data_fingerprint="synth-fp")
    j = ExecutionJournal(tmp_event_log, run_id=ident.run_id)
    run_min_kernel(fused_panel, verbose=False, mode=ResearchMode.FORMAL,
                   event_log=tmp_event_log, identity=ident, journal=j)
    rebuilder = JournalRebuilder(_ReadOnlyWrapper(_events(tmp_event_log)),
                                 run_id=ident.run_id)
    report = rebuilder.report()
    assert report["context"]["run_id"] == ident.run_id
    assert "kernel_run" in report["tool_results"]

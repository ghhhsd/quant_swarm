"""Q63 AutoCheckpoint 自动接线 + 只读重建加速 可失败断言（含负向对照）。

核心防护：检查点必须在 state 已 fold 到最新位点之后捕获。若沿用
event_log.install_auto_checkpoint（在 append 内部触发），SNAPSHOT 落盘时内存
state 尚未更新 → 检查点位含该事件、状态却缺它 → 恢复后该 effect 永久丢失。
本测试用"检查点状态含触发点 effect"直接钉死这个顺序。
"""
from __future__ import annotations

import pytest

from quant_swarm.core import events as ev
from quant_swarm.core.event_log import CheckpointError
from quant_swarm.core.replay import (
    ExecutionJournal, ExecutionState, JournalRebuilder, step_key,
)


class _ReadOnlyWrapper:
    """只读句柄：满足协议但没有 append（与写句柄严格隔离）。"""
    def __init__(self, events):
        self._events = list(events)

    def get_events(self):
        return list(self._events)

    def query(self, *args, **kwargs):
        return list(self._events)


def _key(name, value):
    return step_key("entry", name, {"x": value})


def _journal(log, interval=2, keep=3, run_id="run-1"):
    return ExecutionJournal(log, run_id=run_id,
                            auto_checkpoint_interval=interval,
                            auto_checkpoint_keep=keep)


# ----------------------------------------------------------------------
# 1. 自动触发：阈值 / 状态新鲜度 / 回收
# ----------------------------------------------------------------------
def test_auto_checkpoint_triggers_after_threshold(tmp_event_log):
    """跨阈值自动落检查点；未跨阈值不落。"""
    j = _journal(tmp_event_log, interval=4)
    j.call("entry", "a", {"x": 1}, lambda: {"v": 1})
    assert tmp_event_log.checkpoint_store.list_checkpoints() == []

    j.call("entry", "b", {"x": 2}, lambda: {"v": 2})
    stored = tmp_event_log.checkpoint_store.list_checkpoints()
    assert len(stored) == 1, f"两次 call 共 4 条事件，应触发 1 个检查点: {stored}"
    assert stored[0].checkpoint.last_seq == 4
    assert any(e.event_type == ev.CHECKPOINT_CREATED
               for e in tmp_event_log.get_events())


def test_auto_checkpoint_captures_triggering_effect(tmp_event_log):
    """关键断言：检查点状态必须含触发点那一步（state 先 fold、后落盘）。"""
    j = _journal(tmp_event_log, interval=2)
    j.call("entry", "a", {"x": 1}, lambda: {"v": 1})
    stored = tmp_event_log.checkpoint_store.list_checkpoints()
    assert len(stored) == 1
    captured = stored[0].checkpoint.projections["execution"]
    assert _key("a", 1) in captured["effects"], "触发点 effect 不能被检查点漏掉"
    assert captured["cursor"] == _key("a", 1)
    assert captured["progress"]["a"] == {"v": 1}


def test_auto_checkpoint_prunes_keep(tmp_event_log):
    """旧检查点按 keep 回收；事件流不受影响。"""
    j = _journal(tmp_event_log, interval=2, keep=2)
    for i in range(1, 6):
        j.call("entry", f"s{i}", {"x": i}, lambda i=i: {"v": i})
    stored = tmp_event_log.checkpoint_store.list_checkpoints()
    assert len(stored) == 2, f"应只保留最近 2 个，实际 {len(stored)}"
    assert [x.checkpoint.last_seq for x in stored] == sorted(
        x.checkpoint.last_seq for x in stored)


def test_auto_checkpoint_failure_does_not_block_write(tmp_event_log, monkeypatch):
    """负向对照：检查点落盘失败不阻断 effect 写入（可丢弃加速结构）。"""
    j = _journal(tmp_event_log, interval=1)

    def _boom(name, projections):
        raise CheckpointError("模拟检查点失败")

    monkeypatch.setattr(tmp_event_log, "create_checkpoint", _boom)
    result, replayed = j.call("entry", "a", {"x": 1}, lambda: {"v": 1})
    assert result == {"v": 1} and replayed is False
    assert any(e.event_type == ev.EXEC_STEP_SNAPSHOT
               for e in tmp_event_log.get_events())


# ----------------------------------------------------------------------
# 2. 只读重建加速：结果一致 / 零副作用 / 对账失败退化 / 跨 run 隔离
# ----------------------------------------------------------------------
def test_rebuilder_accelerates_and_matches_truth(tmp_event_log):
    """checkpoint 加速回放结果与全量 fold 完全一致，且回放条数更少。"""
    j = _journal(tmp_event_log, interval=2)
    for i in range(1, 4):
        j.call("entry", f"s{i}", {"x": i}, lambda i=i: {"v": i})
    events = tmp_event_log.get_events()
    before = len(events)
    fast = JournalRebuilder(_ReadOnlyWrapper(events), run_id="run-1",
                            checkpoint_store=tmp_event_log.checkpoint_store)
    accelerated = fast.rebuild()
    truth = ExecutionState.from_events(events, run_id="run-1")
    assert accelerated.export_state() == truth.export_state()
    assert fast.last_checkpoint is not None, "应命中检查点（加速真发生）"
    assert 0 < fast.last_replayed_events < before

    # 零副作用：只读路径不 append（尤其不写 CHECKPOINT_RESTORED / REJECTED）
    assert len(tmp_event_log.get_events()) == before
    assert not any(e.event_type in (ev.CHECKPOINT_RESTORED,
                                    ev.CHECKPOINT_REJECTED)
                   for e in tmp_event_log.get_events())


def test_rebuilder_degrades_to_full_fold_on_drift(tmp_event_log):
    """负向对照：检查点位点哈希被篡改 → 退化全量 fold，结果仍等于真相。"""
    j = _journal(tmp_event_log, interval=2)
    for i in range(1, 4):
        j.call("entry", f"s{i}", {"x": i}, lambda i=i: {"v": i})
    # 篡改全部检查点（否则会回退命中更旧的那个，测不到"退化全量"）
    for item in tmp_event_log.checkpoint_store.list_checkpoints():
        bad = type(item.checkpoint)(
            item.checkpoint.version, item.checkpoint.last_seq, "tampered",
            item.checkpoint.created_at, dict(item.checkpoint.projections),
            item.checkpoint.source_path)
        tmp_event_log.checkpoint_store.save(item.name, bad)

    events = tmp_event_log.get_events()
    rebuilder = JournalRebuilder(_ReadOnlyWrapper(events), run_id="run-1",
                                 checkpoint_store=tmp_event_log.checkpoint_store)
    rebuilt = rebuilder.rebuild()
    truth = ExecutionState.from_events(events, run_id="run-1")
    assert rebuilt.export_state() == truth.export_state()
    assert rebuilder.last_checkpoint is None, "对账失败不得带错状态继续"


def test_rebuilder_ignores_other_run_checkpoint(tmp_event_log):
    """跨 run 隔离：只存在 A 的检查点时，B 的重建不能借用它。"""
    ja = _journal(tmp_event_log, interval=2, run_id="run-A")
    ja.call("entry", "a", {"x": 1}, lambda: {"v": "A"})
    events = tmp_event_log.get_events()
    rb = JournalRebuilder(_ReadOnlyWrapper(events), run_id="run-B",
                          checkpoint_store=tmp_event_log.checkpoint_store)
    rebuilt = rb.rebuild()
    assert rb.last_checkpoint is None
    assert rebuilt.export_state() == ExecutionState.from_events(
        events, run_id="run-B").export_state()


def test_rebuilder_context_from_checkpoint(tmp_event_log):
    """加速路径也能补齐 RESEARCH_MODE_ENTERED 身份（位点前声明单独 fold）。"""
    from quant_panel import ResearchMode
    from quant_swarm.core.run_identity import RunIdentity

    ident = RunIdentity.create(ResearchMode.FORMAL, run_id="run-ctx",
                               data_fingerprint="synth-fp")
    # 用最小事件序列模拟：先声明身份再落 effect（声明位点 < 检查点位点）
    tmp_event_log.append(ev.RESEARCH_MODE_ENTERED, {
        "run_id": ident.run_id, "mode": ResearchMode.FORMAL.value,
        "fused_fingerprint": "synth-fp",
    }, scope={"run_id": ident.run_id})
    j = ExecutionJournal.attach(tmp_event_log, ident,
                                auto_checkpoint_interval=2)
    j.call("entry", "a", {"x": 1}, lambda: {"v": 1})

    events = tmp_event_log.get_events()
    rb = JournalRebuilder(_ReadOnlyWrapper(events), run_id=ident.run_id,
                          checkpoint_store=tmp_event_log.checkpoint_store)
    report = rb.report()
    assert report["context"]["run_id"] == ident.run_id
    assert report["context"]["fused_fingerprint"] == "synth-fp"
    assert report["tool_results"]["a"] == {"v": 1}


# ----------------------------------------------------------------------
# 3. 生产接线：run_full 透传 journal 到 MINE 阶段
# ----------------------------------------------------------------------
def test_run_full_passes_journal_to_mine(monkeypatch, tmp_path):
    """组合根装配的 journal 必须能透传进 run_full 的 MINE 阶段。"""
    from quant_panel import ResearchMode
    from quant_swarm.core.event_log import create_event_log
    from quant_swarm.core.run_identity import RunIdentity
    import importlib
    full_mod = importlib.import_module("quant_swarm.orchestration.run_full")

    log = create_event_log(str(tmp_path / "wiring.db"))
    ident = RunIdentity.create(ResearchMode.FORMAL, run_id="run-wire",
                               data_fingerprint="synth")
    journal = ExecutionJournal.attach(log, ident, auto_checkpoint_interval=4)
    seen = {}

    class _Stop(Exception):
        pass

    def _fake_kernel(panel, *, mode, event_log, identity=None, journal=None, **kw):
        seen["journal"] = journal  # 捕获 run_full 传入的 journal
        raise _Stop()  # 到 MINE 即止，无需构造后续阶段的完整结果

    monkeypatch.setattr(full_mod, "run_min_kernel", _fake_kernel)
    with pytest.raises(_Stop):
        full_mod.run_full(object(), mode=ResearchMode.FORMAL, event_log=log,
                          identity=ident, journal=journal)
    assert seen["journal"] is journal, "组合根装配的 journal 未透传到 MINE"

"""run 级生命周期与恢复点（G1 白纸决策：长任务的中断恢复点，run 级而非仅事件流级）。

本测试验证三件事：

1. **RunPhase**：长任务阶段枚举，按序推进，非法跳阶段确定性拒绝；
2. **RunCheckpoint**：run 级恢复点**落事件流**（不是独立文件），符合
   「checkpoint 落 C 层事实源、图状态只是投影」红线；
3. **RunRecovery**：从事件流重建 run 状态（已完成阶段 / 当前阶段 / 进度），
   判断中断点，支持从断点续跑而非从头重跑。

与既有投影级 checkpoint 的区别：
- 投影级 checkpoint（checkpoint.py）：绑定 last_seq/last_hash，恢复**内存投影**；
- run 级恢复点（本模块）：落事件流记录**阶段完成**，恢复**运行进度**。

负向对照：
- 中断点之后的阶段不误判为已完成；
- 非法跨阶段推进被拒；
- 未启动/已关闭的 run 无法标记阶段完成；
- run 级恢复点与事件流对账失败确定性拒绝（run_id 错配）。
"""
from __future__ import annotations

import pytest

from quant_swarm.core import events as flow_events
from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog
from quant_swarm.core.ops.run_lifecycle import (
    RunCheckpoint,
    RunPhase,
    RunRecovery,
    RunLifecycleError,
    STAGES_ORDERED,
)


@pytest.fixture
def event_log(tmp_path):
    return SqliteEventLog(str(tmp_path / "events.db"))


def _start_and_complete(cp: RunCheckpoint, *phases: RunPhase) -> None:
    """辅助：start + 依次完成若干阶段（模拟一次正常推进）。"""
    cp.start()
    for p in phases:
        cp.mark_completed(p)


# ---------------------------------------------------------------------------
# RunPhase
# ---------------------------------------------------------------------------

def test_stages_ordered_are_well_defined():
    """阶段有序且覆盖全部阶段（无遗漏、无重复）。"""
    assert len(STAGES_ORDERED) == len(RunPhase)
    assert len(STAGES_ORDERED) == len(set(STAGES_ORDERED))
    assert STAGES_ORDERED[0] is RunPhase.COLD_START


def test_phase_index_ordering():
    """阶段序号单调，可用于「已完成阶段」判定。"""
    for i, phase in enumerate(STAGES_ORDERED):
        assert phase.index == i


# ---------------------------------------------------------------------------
# RunCheckpoint：run 级恢复点落事件流
# ---------------------------------------------------------------------------

def test_checkpoint_marks_phase_completed_writes_event(event_log):
    """标记阶段完成 → 落 RUN_PHASE_COMPLETED 事件，带 run_id（scope）+ phase。"""
    cp = RunCheckpoint(event_log, run_id="run-1")
    cp.start()
    cp.mark_completed(RunPhase.COLD_START)
    cp.mark_completed(RunPhase.INGEST)

    completed = flow_events.RUN_PHASE_COMPLETED
    hits = [e for e in event_log.get_events() if e.event_type == completed]
    assert len(hits) == 2
    # run_id 走 P1 作用域（payload["_scope"]["run_id"]），phase 走普通载荷。
    assert all(h.scope["run_id"] == "run-1" for h in hits)
    assert {h.payload["phase"] for h in hits} == {
        RunPhase.COLD_START.value, RunPhase.INGEST.value,
    }


def test_checkpoint_is_in_event_stream_not_separate_file(event_log):
    """恢复点不是独立文件：只能通过事件流查询到（真相源唯一）。"""
    cp = RunCheckpoint(event_log, run_id="run-1")
    cp.start()
    cp.mark_completed(RunPhase.COLD_START)
    cp.mark_completed(RunPhase.INGEST)
    cp.mark_completed(RunPhase.MINE)

    rec = RunRecovery(event_log).recover("run-1")
    assert rec.completed_phases == {
        RunPhase.COLD_START, RunPhase.INGEST, RunPhase.MINE,
    }


def test_mark_completed_rejects_bad_run_state(event_log):
    """未 start 的 run 不能标记阶段完成（必须显式生命周期）。"""
    cp = RunCheckpoint(event_log, run_id="run-x")
    with pytest.raises(RunLifecycleError):
        cp.mark_completed(RunPhase.COLD_START)


# ---------------------------------------------------------------------------
# RunRecovery：从事件流重建 + 中断点判定
# ---------------------------------------------------------------------------

def test_recover_rebuilds_completed_phases(event_log):
    """从事件流重建已完成阶段集合。"""
    cp = RunCheckpoint(event_log, run_id="run-1")
    _start_and_complete(cp, RunPhase.COLD_START, RunPhase.INGEST)

    rec = RunRecovery(event_log).recover("run-1")
    assert rec.completed_phases == {RunPhase.COLD_START, RunPhase.INGEST}
    assert rec.current_phase is RunPhase.INGEST
    assert rec.next_phase is RunPhase.MINE


def test_recover_returns_resume_point_not_from_scratch(event_log):
    """中断后恢复：下一阶段 = 第一个未完成阶段，而非 COLD_START。"""
    cp = RunCheckpoint(event_log, run_id="run-1")
    _start_and_complete(cp, RunPhase.COLD_START, RunPhase.INGEST)

    rec = RunRecovery(event_log).recover("run-1")
    assert rec.resume_from is RunPhase.MINE
    assert rec.resume_from is not RunPhase.COLD_START


def test_recover_ignores_later_phases_after_interruption(event_log):
    """负向对照：中断点之后的阶段不误判为已完成。"""
    cp = RunCheckpoint(event_log, run_id="run-1")
    _start_and_complete(cp, RunPhase.COLD_START)  # 只完成 COLD_START 就中断

    rec = RunRecovery(event_log).recover("run-1")
    assert RunPhase.MINE not in rec.completed_phases
    assert rec.resume_from is RunPhase.INGEST


def test_recover_unknown_run_raises(event_log):
    """负向对照：run_id 错配 → 确定性拒绝（不留静默空状态）。"""
    with pytest.raises(RunLifecycleError):
        RunRecovery(event_log).recover("no-such-run")


def test_recover_empty_run_raises(event_log):
    """负向对照：无任何阶段事件的 run 视为未启动，拒绝恢复。"""
    with pytest.raises(RunLifecycleError):
        RunRecovery(event_log).recover("run-1")


def test_checkpoint_progress_snapshot(event_log):
    """阶段内进度快照可随阶段完成落盘（恢复时带出）。"""
    cp = RunCheckpoint(event_log, run_id="run-1")
    cp.start()
    cp.mark_completed(RunPhase.COLD_START)
    cp.mark_completed(RunPhase.INGEST, progress={"assets": 30, "days": 150})

    rec = RunRecovery(event_log).recover("run-1")
    assert rec.progress.get(RunPhase.INGEST.value) == {"assets": 30, "days": 150}


def test_illegal_phase_jump_rejected(event_log):
    """负向对照：跳过未完成阶段直接标记后续阶段被拒（防「看起来跑完」）。"""
    cp = RunCheckpoint(event_log, run_id="run-1")
    cp.start()
    cp.mark_completed(RunPhase.COLD_START)
    # 直接标记 GRADE（跳过 INGEST/MINE）→ 拒绝。
    with pytest.raises(RunLifecycleError):
        cp.mark_completed(RunPhase.GRADE)


def test_closed_run_rejects_new_phase(event_log):
    """负向对照：已关闭的 run 不能继续标记阶段。"""
    cp = RunCheckpoint(event_log, run_id="run-1")
    cp.start()
    cp.mark_completed(RunPhase.COLD_START)
    cp.close()

    with pytest.raises(RunLifecycleError):
        cp.mark_completed(RunPhase.INGEST)


def test_start_is_idempotent_guard(event_log):
    """负向对照：重复 start 拒绝（生命周期起点唯一）。"""
    cp = RunCheckpoint(event_log, run_id="run-1")
    cp.start()
    with pytest.raises(RunLifecycleError):
        cp.start()


# ---------------------------------------------------------------------------
# Q49：从断点续跑（resume 构造器）——不重放已完成阶段
# ---------------------------------------------------------------------------

def test_resume_continues_from_resume_point(event_log):
    """恢复后从第一个未完成阶段继续，已完成阶段不重放。"""
    cp = RunCheckpoint(event_log, run_id="run-r")
    cp.start()
    cp.mark_completed(RunPhase.COLD_START)
    cp.mark_completed(RunPhase.INGEST)
    res = RunRecovery(event_log).recover("run-r")
    assert res.resume_from is RunPhase.MINE

    resumed = RunCheckpoint.resume(event_log, res)
    resumed.mark_completed(RunPhase.MINE)  # 直接从 MINE 推进，不重放前两阶段
    after = RunRecovery(event_log).recover("run-r")
    assert RunPhase.MINE in after.completed_phases
    assert after.resume_from is RunPhase.GRADE

    # 已完成阶段只写一次（无重放）：RUN_PHASE_COMPLETED 中 MINE 恰好 1 条
    completed = [e for e in event_log.get_events()
                 if e.event_type == flow_events.RUN_PHASE_COMPLETED]
    assert sum(e.payload["phase"] == RunPhase.MINE.value for e in completed) == 1
    # 起点唯一：RUN_PHASE_STARTED 只有 1 条（resume 不重复写）
    started = [e for e in event_log.get_events()
               if e.event_type == flow_events.RUN_PHASE_STARTED]
    assert len(started) == 1
    # 留痕：写了一条 RUN_PHASE_RESUMED，from_phase=MINE
    resumed_events = [e for e in event_log.get_events()
                      if e.event_type == flow_events.RUN_PHASE_RESUMED]
    assert len(resumed_events) == 1
    assert resumed_events[0].payload["from_phase"] == RunPhase.MINE.value


def test_resume_rejects_replaying_completed_phase(event_log):
    """负向对照：恢复后不能重放已完成阶段（阶段乱序被拒）。"""
    cp = RunCheckpoint(event_log, run_id="run-r")
    cp.start()
    cp.mark_completed(RunPhase.COLD_START)
    res = RunRecovery(event_log).recover("run-r")
    resumed = RunCheckpoint.resume(event_log, res)
    with pytest.raises(RunLifecycleError):
        resumed.mark_completed(RunPhase.COLD_START)  # 已完成阶段不可再标


def test_resume_all_complete_refuses_more(event_log):
    """负向对照：全部阶段完成后恢复，_current=None，任何推进被拒。"""
    from quant_swarm.core.ops.run_lifecycle import STAGES_ORDERED
    cp = RunCheckpoint(event_log, run_id="run-r")
    cp.start()
    for phase in STAGES_ORDERED:
        cp.mark_completed(phase)
    res = RunRecovery(event_log).recover("run-r")
    assert res.resume_from is None
    resumed = RunCheckpoint.resume(event_log, res)
    with pytest.raises(RunLifecycleError):
        resumed.mark_completed(RunPhase.PROMOTE)


def test_recovery_with_stages_subset(event_log):
    """生产子集 stages：只认本次序列内的阶段，REFLECT 不混入。"""
    from quant_swarm.core.ops.run_lifecycle import PRODUCTION_STAGES
    cp = RunCheckpoint(event_log, run_id="run-p", stages=PRODUCTION_STAGES)
    cp.start()  # 从 COLD_START 起
    cp.mark_completed(RunPhase.COLD_START)
    cp.mark_completed(RunPhase.INGEST)
    cp.mark_completed(RunPhase.MINE)
    res = RunRecovery(event_log, stages=PRODUCTION_STAGES).recover("run-p")
    assert res.stages == PRODUCTION_STAGES
    assert res.resume_from is RunPhase.GRADE  # 跳过 REFLECT 直接到 GRADE
    assert RunPhase.REFLECT not in res.completed_phases

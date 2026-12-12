"""轨迹记录器测试。"""
import pytest
import time
from quant_swarm.main_tier.l3_evolution import (
    TrajectoryRecorder, TrajectoryStep,
)
from quant_swarm.core.event_log import SqliteEventLog


def test_trajectory_basic(tmp_path):
    """基本轨迹记录。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    # 模拟事件
    log.append("narrative_committed", {"hid": "h_001", "narrative_hash": "abc"})
    time.sleep(0.01)
    log.append("factor_gate_passed", {"hid": "h_001"})
    time.sleep(0.01)
    log.append("vag_decision", {
        "hid": "h_001", "admitted": True,
        "statistical": {"mean_oos_sharpe": 0.45},
    })

    recorder = TrajectoryRecorder(log)
    traj = recorder.get_trajectory("h_001")
    assert traj.fid == "h_001"
    assert len(traj.events) >= 3
    assert traj.reward == 0.45
    assert traj.failed_step is None


def test_trajectory_failure_detection(tmp_path):
    """失败步骤检测。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    log.append("narrative_committed", {"hid": "h_002"})
    time.sleep(0.01)
    log.append("factor_gate_failed", {
        "hid": "h_002",
        "message": "方向不一致",
    })

    recorder = TrajectoryRecorder(log)
    traj = recorder.get_trajectory("h_002")
    assert traj.failed_step == "factor_gate_failed"
    assert "方向" in traj.failure_reason


def test_get_failed_trajectories(tmp_path):
    """获取所有失败轨迹。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    log.append("narrative_committed", {"hid": "h_ok"})
    time.sleep(0.01)
    log.append("vag_decision", {
        "hid": "h_ok", "admitted": True,
        "statistical": {"mean_oos_sharpe": 0.5},
    })
    time.sleep(0.01)
    log.append("narrative_committed", {"hid": "h_fail"})
    time.sleep(0.01)
    log.append("factor_gate_failed", {
        "hid": "h_fail", "message": "test",
    })

    recorder = TrajectoryRecorder(log)
    failed = recorder.get_failed_trajectories()
    assert len(failed) == 1
    assert failed[0].fid == "h_fail"


def test_extract_segment(tmp_path):
    """提取轨迹段。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    log.append("narrative_committed", {"hid": "h_003"})
    time.sleep(0.01)
    log.append("favor_passed", {"hid": "h_003"})

    recorder = TrajectoryRecorder(log)
    seg = recorder.extract_segment("h_003",
                                   TrajectoryStep.FAVOR_PASSED)
    assert seg is not None
    assert seg.fid == "h_003"
    assert seg.reward == 1.0


def test_invalidate_index(tmp_path):
    """索引失效后可重建。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    log.append("narrative_committed", {"hid": "h_001"})

    recorder = TrajectoryRecorder(log)
    traj1 = recorder.get_trajectory("h_001")
    n1 = len(traj1.events)

    # 新增事件
    log.append("factor_gate_passed", {"hid": "h_001"})
    recorder.invalidate_index()

    traj2 = recorder.get_trajectory("h_001")
    assert len(traj2.events) > n1
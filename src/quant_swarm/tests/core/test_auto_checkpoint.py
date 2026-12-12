"""自动检查点触发 + 旧快照回收（可失败断言，含负向对照）。

背景：checkpoint 模块（v5.8 P1）已具备 create/restore/verify/replay 能力，
但"自动调度"未接——事件量增长后需要人工手动 create_checkpoint。本测试验证：
1. install_auto_checkpoint 后，append 跨过 interval 阈值即自动落检查点；
2. 未跨阈值不落（不产生多余检查点）；
3. 旧检查点按 keep 回收（只删检查点文件，绝不改写事件流）；
4. 负向对照：keep<=0 全删、非法 keep 报错、自动检查点失败不阻断事件写入。
"""
import pytest

from quant_swarm.core.event_log import (
    CheckpointError, AutoCheckpoint, SqliteEventLog,
)
from quant_swarm.core.session.manager import SessionManager


def _log(tmp_path, name="events.db"):
    return SqliteEventLog(str(tmp_path / name))


def _seed_session(log, n_rounds=3):
    """往 log 里塞若干 session 记忆事件，返回 manager 投影。"""
    manager = SessionManager(log)
    s = manager.create_session("u1", "research")
    for i in range(n_rounds):
        manager.append_session_memory(s.session_id, {"round": i})
    return manager


# ----------------------------------------------------------------------
# 正向：跨阈值自动触发 + 回收
# ----------------------------------------------------------------------
def test_auto_checkpoint_triggers_on_interval(tmp_path):
    log = _log(tmp_path)
    manager = SessionManager(log)
    # interval 设小值便于测试：每 5 条事件触发一次
    auto = log.install_auto_checkpoint(
        {"session": manager}, interval=5, keep=3, prefix="t")

    s = manager.create_session("u1", "research")
    for i in range(12):
        manager.append_session_memory(s.session_id, {"round": i})

    stored = log.checkpoint_store.list_checkpoints()
    names = [x.name for x in stored]
    # 12 次 append 应触发至少 2 个检查点（5 条 / 10 条处）
    assert len(names) >= 2, f"应触发 >=2 个检查点，实际 {names}"
    assert all(n.startswith("t-") for n in names)
    # 最近一个检查点的位点不超过当前事件数
    assert stored[-1].checkpoint.last_seq <= log.size()
    # 自动检查点写入的事件留痕
    cps = [e for e in log.events if e.event_type == "checkpoint_created"]
    assert len(cps) == len(names)


def test_auto_checkpoint_noop_below_interval(tmp_path):
    log = _log(tmp_path)
    manager = SessionManager(log)
    log.install_auto_checkpoint({"session": manager}, interval=1000, keep=3)

    s = manager.create_session("u1", "research")
    for i in range(3):
        manager.append_session_memory(s.session_id, {"round": i})

    stored = log.checkpoint_store.list_checkpoints()
    assert stored == [], f"未跨阈值不应落检查点，实际 {[x.name for x in stored]}"


def test_auto_checkpoint_prunes_old_snapshots(tmp_path):
    log = _log(tmp_path)
    manager = SessionManager(log)
    # interval=2 高频触发，keep=2 只保留最近 2 个
    log.install_auto_checkpoint(
        {"session": manager}, interval=2, keep=2, prefix="p")

    s = manager.create_session("u1", "research")
    for i in range(20):
        manager.append_session_memory(s.session_id, {"round": i})

    stored = log.checkpoint_store.list_checkpoints()
    assert len(stored) == 2, f"应只保留 2 个检查点，实际 {len(stored)}"
    # 事件流未被回收破坏：全量投影仍一致
    oracle = SessionManager(log)
    assert oracle.snapshot_state() == manager.snapshot_state()


def test_prune_keeps_most_recent_by_seq(tmp_path):
    log = _log(tmp_path)
    manager = SessionManager(log)
    # 手动造 5 个检查点，再 prune(keep=3)
    for i in range(5):
        log.create_checkpoint(f"m-{i}", {"session": manager})
        manager.append_session_memory("u1", {"round": i})
    removed = log.checkpoint_store.prune(keep=3)
    assert len(removed) == 2, f"应回收 2 个旧检查点，实际 {removed}"
    remaining = [x.name for x in log.checkpoint_store.list_checkpoints()]
    assert remaining == ["m-2", "m-3", "m-4"], f"应保留最近 3 个，实际 {remaining}"


# ----------------------------------------------------------------------
# 负向对照
# ----------------------------------------------------------------------
def test_prune_negative_keep_rejected(tmp_path):
    log = _log(tmp_path)
    with pytest.raises(CheckpointError, match="keep"):
        log.checkpoint_store.prune(keep=-1)


def test_prune_keep_zero_removes_all(tmp_path):
    log = _log(tmp_path)
    manager = SessionManager(log)
    log.create_checkpoint("z-0", {"session": manager})
    removed = log.checkpoint_store.prune(keep=0)
    assert "z-0" in removed
    assert log.checkpoint_store.list_checkpoints() == []


def test_auto_checkpoint_failure_does_not_block_events(tmp_path, monkeypatch):
    """自动检查点失败（如投影缺失）不阻断事件写入——它是可丢弃的加速结构。"""
    log = _log(tmp_path)
    manager = SessionManager(log)
    auto = log.install_auto_checkpoint(
        {"session": manager}, interval=1, keep=3)

    # 让 create_checkpoint 抛错，模拟检查点失败
    def _boom(name, projections):
        raise CheckpointError("模拟检查点失败")
    monkeypatch.setattr(log, "create_checkpoint", _boom)

    s = manager.create_session("u1", "research")
    # 事件写入不应被检查点失败阻断
    for i in range(5):
        manager.append_session_memory(s.session_id, {"round": i})
    assert log.size() >= 5

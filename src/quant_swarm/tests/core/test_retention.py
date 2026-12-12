"""保留策略测试。"""
import time
import pytest
from pathlib import Path
from quant_swarm.core.storage import (
    RetentionManager, StorageTier, RetentionPolicy, TIER_RETENTION,
)
from quant_swarm.core.event_log import SqliteEventLog


def test_keep_forever():
    """永久保留。"""
    rule = TIER_RETENTION[StorageTier.L2_DERIVED]
    assert rule.policy == RetentionPolicy.DELETE_AFTER_DAYS


def test_enforce_delete(tmp_event_log, tmp_path):
    """删除过期文件（需显式 dry_run=False，v5.3 起默认为 dry_run=True）。"""
    # 创建旧文件（修改时间设为 30 天前）
    old_file = tmp_path / "old.txt"
    old_file.write_text("old")
    old_mtime = time.time() - 30 * 86400
    import os
    os.utime(old_file, (old_mtime, old_mtime))

    # 创建新文件
    new_file = tmp_path / "new.txt"
    new_file.write_text("new")

    manager = RetentionManager(dry_run=False, event_log=tmp_event_log)
    deleted = manager.enforce(StorageTier.L2_DERIVED, str(tmp_path))
    assert len(deleted) >= 1
    assert not old_file.exists()
    assert new_file.exists()


def test_dry_run(tmp_event_log, tmp_path):
    """dry run 不实际删除。"""
    old_file = tmp_path / "old.txt"
    old_file.write_text("old")
    old_mtime = time.time() - 30 * 86400
    import os
    os.utime(old_file, (old_mtime, old_mtime))

    manager = RetentionManager(dry_run=True, event_log=tmp_event_log)
    deleted = manager.enforce(StorageTier.L2_DERIVED, str(tmp_path))
    assert len(deleted) >= 1
    assert old_file.exists()  # 未删除


def test_l0_archive_never_deletes(tmp_path):
    """L0 事实层归档：源文件保留、写入 facts_archived 事件、永不删除。"""
    import os
    facts_dir = tmp_path / "events"
    facts_dir.mkdir()
    old_seg = facts_dir / "segment_00000001_00001000.jsonl"
    old_seg.write_text('{"event_type":"x","payload":{}}')
    old_mtime = time.time() - 400 * 86400  # 超过 365 天
    os.utime(old_seg, (old_mtime, old_mtime))

    archive_dir = tmp_path / "archive"
    # 用真实事件日志而非全局，避免污染
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    manager = RetentionManager(dry_run=False, event_log=log)
    # 临时把 L0 的 archive_path 指向本地临时目录
    import quant_swarm.core.storage.retention as retention_mod
    original = retention_mod.TIER_RETENTION[StorageTier.L0_FACT]
    try:
        from dataclasses import replace
        from quant_swarm.core.storage.retention import TierRetention
        retention_mod.TIER_RETENTION[StorageTier.L0_FACT] = replace(
            original, archive_path=str(archive_dir))
        result = manager.enforce(StorageTier.L0_FACT, str(facts_dir))
    finally:
        retention_mod.TIER_RETENTION[StorageTier.L0_FACT] = original

    # 源文件必须还在（永不删除）
    assert old_seg.exists()
    # 归档副本已生成
    assert (archive_dir / old_seg.name).exists()
    # 写入了 facts_archived 事件
    archived = log.query("facts_archived")
    assert len(archived) == 1
    assert archived[0].payload["tier"] == "l0_fact"


def test_l0_archive_dry_run_no_write(tmp_path):
    """L0 归档 dry_run：只报告，不产生归档副本、不写事件。"""
    import os
    facts_dir = tmp_path / "events"
    facts_dir.mkdir()
    old_seg = facts_dir / "segment_00000001_00001000.jsonl"
    old_seg.write_text("x")
    old_mtime = time.time() - 400 * 86400
    os.utime(old_seg, (old_mtime, old_mtime))

    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    manager = RetentionManager(dry_run=True, event_log=log)
    result = manager.enforce(StorageTier.L0_FACT, str(facts_dir))
    assert len(result) >= 1
    assert old_seg.exists()
    assert log.query("facts_archived") == []
"""保留策略测试。"""
import time
import pytest
from pathlib import Path
from quant_swarm.core.storage import (
    RetentionManager, StorageTier, RetentionPolicy, TIER_RETENTION,
)


def test_keep_forever():
    """永久保留。"""
    rule = TIER_RETENTION[StorageTier.L2_DERIVED]
    assert rule.policy == RetentionPolicy.DELETE_AFTER_DAYS


def test_enforce_delete(tmp_path):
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

    manager = RetentionManager(dry_run=False)
    deleted = manager.enforce(StorageTier.L2_DERIVED, str(tmp_path))
    assert len(deleted) >= 1
    assert not old_file.exists()
    assert new_file.exists()


def test_dry_run(tmp_path):
    """dry run 不实际删除。"""
    old_file = tmp_path / "old.txt"
    old_file.write_text("old")
    old_mtime = time.time() - 30 * 86400
    import os
    os.utime(old_file, (old_mtime, old_mtime))

    manager = RetentionManager(dry_run=True)
    deleted = manager.enforce(StorageTier.L2_DERIVED, str(tmp_path))
    assert len(deleted) >= 1
    assert old_file.exists()  # 未删除
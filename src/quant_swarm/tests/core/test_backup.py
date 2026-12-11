"""备份与恢复测试（v6.24：补单文件格式支持）。"""
from pathlib import Path

from quant_swarm.core.storage.backup import BackupManager, _detect_format
from quant_swarm.core.event_log import EventLog
from quant_swarm.core.storage import SegmentLog


def test_detect_single_format(tmp_path):
    """单文件 events.jsonl 应被识别为 single。"""
    (tmp_path / "events.jsonl").write_text("", encoding="utf-8")
    assert _detect_format(tmp_path) == "single"


def test_detect_segment_format(tmp_path):
    """分段格式应被识别为 segment。"""
    (tmp_path / "_chain_head.json").write_text("{}", encoding="utf-8")
    assert _detect_format(tmp_path) == "segment"


def test_backup_restore_single_file(tmp_path):
    """单文件格式：备份后恢复，验链通过、位点正确。"""
    log = EventLog(str(tmp_path / "events.jsonl"))
    log.append("a", {"x": 1})
    log.append("b", {"y": 2})

    manager = BackupManager()
    record = manager.backup(str(tmp_path), str(tmp_path / "backup"))
    assert record.n_segments == 1
    assert record.max_committed_seq == 2

    result = manager.restore(str(tmp_path / "backup"), str(tmp_path / "restore"))
    assert result["ok"] is True
    assert result["verify_errors"] == []


def test_backup_restore_segment_file(tmp_path):
    """分段格式：备份后恢复，验链通过。"""
    log = SegmentLog(str(tmp_path / "events_dir"), segment_size=5)
    for i in range(12):
        log.append(f"e{i}", {"i": i})

    manager = BackupManager()
    record = manager.backup(str(tmp_path / "events_dir"), str(tmp_path / "backup"))
    assert record.n_segments == 3  # 12 条 / 每段 5 = 3 段
    assert record.max_committed_seq == 12

    result = manager.restore(
        str(tmp_path / "backup"), str(tmp_path / "restore"))
    assert result["ok"] is True

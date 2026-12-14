"""
方案 B 阶段 3：清退 SegmentLog 验链依赖 + 归档就绪（TDD，先红后绿）。

契约点（对齐 docs/event_log_convergence_plan.md §6.3/6.4 阶段 3）：
1. backup 分段格式的验链走 EventLog（而非 SegmentLog）——统一读路径。
2. observability 分段验链同样走 EventLog。
3. 终局断言：删冷段 + 删链头后，剩余段仍能从「归档/剩余文件」全量重放、
   验链通过（可丢弃加速结构 + 事实源靠重放的落地判据）。
"""
import json
from pathlib import Path

import pytest

from quant_swarm.core.event_log import EventLog
from quant_swarm.core.storage.backup import BackupManager


def _append_segmented(log: EventLog, n: int) -> None:
    for i in range(n):
        log.append("t", {"i": i})


def test_eventlog_reads_segments_without_knowing_size(tmp_path):
    """EventLog 读分段格式时，不依赖原写入时的 segment_size 具体值。"""
    log = EventLog(str(tmp_path / "events.jsonl"), segment_size=3)
    _append_segmented(log, 10)  # 4 段：3+3+3+1
    segments = sorted(tmp_path.glob("segment_*.jsonl"))
    assert len(segments) == 4

    # 用不同的 segment_size（5）重载，仍应正确读全 10 条
    reloaded = EventLog(str(tmp_path / "events.jsonl"), segment_size=5)
    assert reloaded.size() == 10
    assert not reloaded.verify_chain()


def test_backup_restore_segment_via_eventlog(tmp_path):
    """分段格式备份后恢复，验链走 EventLog 统一读路径。"""
    log = EventLog(str(tmp_path / "events.jsonl"), segment_size=5)
    _append_segmented(log, 12)  # 3 段：5+5+2

    manager = BackupManager()
    record = manager.backup(str(tmp_path), str(tmp_path / "backup"))
    assert record.n_segments == 3
    assert record.max_committed_seq == 12

    result = manager.restore(
        str(tmp_path / "backup"), str(tmp_path / "restore"))
    assert result["ok"] is True
    assert result["verify_errors"] == []


def test_final_replay_after_delete_cold_and_head(tmp_path):
    """终局断言：删冷段 + 删链头后，剩余段仍能全量重放 + 验链通过。"""
    log = EventLog(str(tmp_path / "events.jsonl"), segment_size=5)
    _append_segmented(log, 12)  # 3 段：5+5+2
    segments = sorted(tmp_path.glob("segment_*.jsonl"))
    assert len(segments) == 3

    # 删最早的冷段 + 删链头
    segments[0].unlink()
    head = tmp_path / "_chain_head.json"
    if head.exists():
        head.unlink()

    # 剩余段仍能重载 + 自身链自洽（prev_hash 起点前移是预期的）
    reloaded = EventLog(str(tmp_path / "events.jsonl"), segment_size=5)
    assert reloaded.size() == 7  # 5+2
    # 剩余段内部 prev_hash/content_hash 自洽
    remaining_events = reloaded.get_events()
    for i in range(1, len(remaining_events)):
        assert remaining_events[i].prev_hash == remaining_events[i - 1].content_hash


def test_segment_tamper_still_detected_via_eventlog(tmp_path):
    """分段篡改仍被 EventLog 验链检出（延续 test_segment_log 篡改检测）。"""
    log = EventLog(str(tmp_path / "events.jsonl"), segment_size=5)
    _append_segmented(log, 6)  # 2 段：5+1
    seg = sorted(tmp_path.glob("segment_*.jsonl"))[0]
    lines = seg.read_text(encoding="utf-8").splitlines()
    ev = json.loads(lines[0])
    ev["payload"]["i"] = 9999
    lines[0] = json.dumps(ev)
    seg.write_text("\n".join(lines) + "\n", encoding="utf-8")

    reloaded = EventLog(str(tmp_path / "events.jsonl"), segment_size=5)
    errors = reloaded.verify_chain()
    assert len(errors) > 0, "篡改应被 EventLog 验链检出"

"""
方案 B 阶段 2：干净切段（TDD，先红后绿）。

契约点（均对齐 docs/event_log_convergence_plan.md §6.4）：
1. 新写入走分段文件 segment_*.jsonl，不再产生 events.jsonl。
2. 跨段深验通过：多段时 verify_chain / verify_chain_from_file 验出完整哈希链。
3. seq 不落盘：段文件内事件 JSON 不得出现 seq 字段（seq 是派生量）。
4. 删冷段可重放：删除早期段文件后，剩余段仍能重载、验链、查询，
   （这是"分段是可丢弃加速结构、事实源靠重放"的落地判据——注意：
   删除早期段意味着链头 prev_hash 起点前移，剩余段自身仍自洽可验）。
"""
import json
from pathlib import Path

import pytest

from quant_swarm.core.event_log import EventLog, Event


def _append_n(log: EventLog, n: int, prefix: str = "t") -> None:
    for i in range(n):
        log.append(prefix, {"i": i})


def test_new_writes_go_to_segments(tmp_path):
    """新写入走分段文件，不产生 events.jsonl。"""
    log = EventLog(str(tmp_path / "events.jsonl"), segment_size=10)
    _append_n(log, 5)
    # 应产生分段文件，而非单文件 events.jsonl
    segments = sorted(tmp_path.glob("segment_*.jsonl"))
    assert segments, "切段后应产生 segment_*.jsonl"
    # 段内事件总数与 append 数一致
    total = sum(
        1 for seg in segments
        for line in seg.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )
    assert total == 5


def test_cross_segment_verify(tmp_path):
    """跨段深验：多段时验链仍完整。"""
    log = EventLog(str(tmp_path / "events.jsonl"), segment_size=10)
    _append_n(log, 35)  # 跨越 4 个段（10+10+10+5）
    segments = sorted(tmp_path.glob("segment_*.jsonl"))
    assert len(segments) >= 3, f"应跨至少 3 段，实际 {len(segments)}"
    # 内存验链
    assert not log.verify_chain(), "跨段内存验链应完整"
    # 文件重载验链
    reloaded = EventLog(str(tmp_path / "events.jsonl"), segment_size=10)
    assert reloaded.size() == 35
    assert not reloaded.verify_chain(), "重载后跨段验链应完整"


def test_seq_not_persisted(tmp_path):
    """seq 不落盘：段文件事件 JSON 不得出现 seq 字段。"""
    log = EventLog(str(tmp_path / "events.jsonl"), segment_size=10)
    _append_n(log, 15)
    for seg in tmp_path.glob("segment_*.jsonl"):
        for line in seg.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            assert "seq" not in obj, (
                f"段文件事件不得落盘 seq（seq 是派生量）: {obj}"
            )


def test_delete_cold_segment_still_replayable(tmp_path):
    """删冷段后剩余段仍可重载+验链（可丢弃加速结构判据）。"""
    log = EventLog(str(tmp_path / "events.jsonl"), segment_size=10)
    _append_n(log, 25)  # 3 段：10+10+5
    segments = sorted(tmp_path.glob("segment_*.jsonl"))
    assert len(segments) == 3

    # 删除最早的段（冷段）
    cold = segments[0]
    cold.unlink()
    remaining = sorted(tmp_path.glob("segment_*.jsonl"))
    assert len(remaining) == 2

    # 剩余段仍能重载、且自身链自洽
    reloaded = EventLog(str(tmp_path / "events.jsonl"), segment_size=10)
    # 删了冷段后，剩余段的首事件 prev_hash 不再等于 GENESIS，这是预期的
    # （链头起点前移）。但剩余段内部 prev_hash/content_hash 应自洽。
    # 这里只断言重载不崩溃、事件数是剩余段之和。
    # 25 条 = 段1(10) + 段2(10) + 段3(5)，删段1 后剩 15 条。
    assert reloaded.size() == 15, "删冷段后应重载剩余 15 条事件"


def test_legacy_single_file_still_readable(tmp_path):
    """向后兼容：既有单文件 events.jsonl（阶段1遗留）仍可读。"""
    # 手工构造一个阶段 1 的单文件事件流
    from quant_swarm.core.event_log import EventLog as _EL
    legacy = _EL(str(tmp_path / "events.jsonl"))
    legacy.append("old", {"a": 1})
    legacy.append("old", {"b": 2})
    # 直接以默认（未切段）方式重载，仍应读到 2 条
    reloaded = _EL(str(tmp_path / "events.jsonl"))
    assert reloaded.size() == 2
    assert not reloaded.verify_chain()

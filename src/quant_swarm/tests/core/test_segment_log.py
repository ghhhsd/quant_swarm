"""事件流分段测试。"""
import json
import pytest
from core.storage import SegmentLog, ChainHead


def test_append_creates_segment(tmp_path):
    """追加创建段文件。"""
    log = SegmentLog(str(tmp_path), segment_size=10)
    log.append("test", {"a": 1})
    assert len(list(tmp_path.glob("segment_*.jsonl"))) == 1


def test_multi_segment_rotation(tmp_path):
    """多段轮转。"""
    log = SegmentLog(str(tmp_path), segment_size=3)
    for i in range(10):
        log.append("test", {"i": i})
    segments = sorted(tmp_path.glob("segment_*.jsonl"))
    assert len(segments) >= 3


def test_chain_head_updated(tmp_path):
    """链头更新。"""
    log = SegmentLog(str(tmp_path), segment_size=10)
    log.append("test", {"a": 1})
    head = log.get_chain_head()
    assert head.max_committed_seq == 1
    assert head.latest_event_hash


def test_verify_chain(tmp_path):
    """验链。"""
    log = SegmentLog(str(tmp_path), segment_size=10)
    for i in range(5):
        log.append("test", {"i": i})
    errors = log.verify_chain(deep=True)
    assert not errors


def test_verify_detects_tampering(tmp_path):
    """验链检测篡改。"""
    log = SegmentLog(str(tmp_path), segment_size=10)
    log.append("test", {"a": 1})

    # 篡改段文件
    seg = sorted(tmp_path.glob("segment_*.jsonl"))[0]
    with open(seg, "r") as f:
        lines = f.readlines()
    ev = json.loads(lines[0])
    ev["payload"]["a"] = 999
    with open(seg, "w") as f:
        f.write(json.dumps(ev) + "\n")

    errors = log.verify_chain(deep=True)
    assert len(errors) > 0


def test_chain_head_persisted(tmp_path):
    """链头持久化。"""
    log1 = SegmentLog(str(tmp_path), segment_size=10)
    log1.append("test", {"a": 1})

    log2 = SegmentLog(str(tmp_path), segment_size=10)
    head = log2.get_chain_head()
    assert head.max_committed_seq == 1
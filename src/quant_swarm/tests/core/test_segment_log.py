"""事件流分段测试。"""
import json
import pytest
from quant_swarm.core.storage import SegmentLog, ChainHead
from quant_swarm.core.event_log.chain_verifier import ChainVerifier
from quant_swarm.core.event_log.event import Event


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


def test_hash_unified_with_eventlog(tmp_path):
    """v5.3 P1-3：SegmentLog 的 content_hash 与 EventLog 的
    ChainVerifier.compute_hash 一致（可互相校验）。

    验证：SegmentLog 写的事件，用 ChainVerifier 以相同字段重算哈希，
    结果与落盘的 content_hash 相等（消除"两套事实源互相验不了"）。
    """
    log = SegmentLog(str(tmp_path), segment_size=10)
    ev = log.append("test", {"a": 1, "b": "x"})

    canonical = Event(
        event_type="test",
        payload={"a": 1, "b": "x"},
        timestamp=ev["timestamp"],
        prev_hash=ev["prev_hash"],
        content_hash="",
    )
    assert ChainVerifier.compute_hash(canonical) == ev["content_hash"]


def test_hash_excludes_seq(tmp_path):
    """v5.3 P1-3：content_hash 不含 seq（seq 只用于排序，不是内容）。

    验证：两个 seq 不同但 event_type/payload/timestamp/prev_hash 相同的
    事件，content_hash 也应相同（因为 seq 不参与哈希）。
    """
    log = SegmentLog(str(tmp_path), segment_size=10)
    e1 = log.append("test", {"a": 1})
    e2 = log.append("test", {"a": 1})

    # seq 递增，但 payload/timestamp 可能不同（timestamp 用 time.time），
    # 这里只验证：content_hash 不因 seq 字段本身而变化——通过重算验证。
    from quant_swarm.core.event_log.chain_verifier import ChainVerifier
    from quant_swarm.core.event_log.event import Event
    for ev in (e1, e2):
        canonical = Event(
            event_type=ev["event_type"],
            payload=ev["payload"],
            timestamp=ev["timestamp"],
            prev_hash=ev["prev_hash"],
            content_hash="",
        )
        assert ChainVerifier.compute_hash(canonical) == ev["content_hash"]
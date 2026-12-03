"""
事件日志测试（v3.1 九条纪律）。

1. append-only（无删除接口）
2. 哈希链
3. 链完整性可校验
4. 单条篡改可检测
5. 链断裂可检测
6. 按类型查询
7. 按时间范围查询
8. 并发安全
9. 持久化 + 重载
"""
import json
import threading
import time

import pytest

from quant_swarm.core.event_log import (
    Event, EventLog, ChainVerifier, EventQuery,
)


def test_append_only():
    log = EventLog(":memory:")
    log.append("test", {"a": 1})
    log.append("test", {"b": 2})
    assert log.size() == 2
    assert not hasattr(log, "delete")
    assert not hasattr(log, "remove")


def test_hash_chain():
    log = EventLog(":memory:")
    e1 = log.append("test", {"a": 1})
    e2 = log.append("test", {"b": 2})
    assert e1.prev_hash == "GENESIS"
    assert e2.prev_hash == e1.content_hash


def test_chain_verification():
    log = EventLog(":memory:")
    log.append("test", {"a": 1})
    log.append("test", {"b": 2})
    log.append("test", {"c": 3})
    errors = log.verify_chain()
    assert not errors


def test_tamper_detection():
    log = EventLog(":memory:")
    log.append("test", {"a": 1})
    log.append("test", {"b": 2})
    event = log.events[1]
    object.__setattr__(event, "payload", {"b": 999})
    errors = log.verify_chain()
    assert len(errors) > 0
    assert "content_hash 不匹配" in errors[0]


def test_chain_break_detection():
    log = EventLog(":memory:")
    log.append("test", {"a": 1})
    log.append("test", {"b": 2})
    event = log.events[1]
    object.__setattr__(event, "prev_hash", "FAKE")
    errors = log.verify_chain()
    assert len(errors) > 0
    assert "prev_hash 不匹配" in errors[0]


def test_query_by_type():
    log = EventLog(":memory:")
    log.append("type_a", {"x": 1})
    log.append("type_b", {"x": 2})
    log.append("type_a", {"x": 3})
    results = log.query("type_a")
    assert len(results) == 2


def test_query_by_time():
    log = EventLog(":memory:")
    log.append("test", {"a": 1})
    time.sleep(0.01)
    log.append("test", {"b": 2})
    time.sleep(0.01)
    log.append("test", {"c": 3})
    start = log.events[0].timestamp
    end = log.events[1].timestamp
    results = log.query(start_time=start, end_time=end)
    assert len(results) >= 2


def test_query_latest():
    log = EventLog(":memory:")
    log.append("test", {"a": 1})
    log.append("test", {"b": 2})
    latest = log.query_latest("test")
    assert latest.payload == {"b": 2}


def test_concurrent_append(tmp_path):
    path = str(tmp_path / "concurrent.jsonl")
    log = EventLog(path)
    n_threads = 4
    n_per_thread = 10

    def worker(thread_id):
        for i in range(n_per_thread):
            log.append("test", {"thread": thread_id, "i": i})

    threads = [
        threading.Thread(target=worker, args=(t,))
        for t in range(n_threads)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert log.size() == n_threads * n_per_thread
    errors = log.verify_chain()
    assert not errors, f"并发后链应完整: {errors[:3]}"


def test_persistence(tmp_path):
    path = str(tmp_path / "persist.jsonl")
    log1 = EventLog(path)
    log1.append("test", {"a": 1})
    log1.append("test", {"b": 2})

    log2 = EventLog(path)
    assert log2.size() == 2
    assert log2.get_last_hash() == log1.get_last_hash()
    assert not log2.verify_chain()


def test_file_verification(tmp_path):
    path = str(tmp_path / "verify.jsonl")
    log = EventLog(path)
    log.append("test", {"a": 1})
    log.append("test", {"b": 2})
    errors = log.verify_chain_from_file()
    assert not errors


def test_event_frozen():
    log = EventLog(":memory:")
    e = log.append("test", {"a": 1})
    with pytest.raises(Exception):
        e.event_type = "modified"
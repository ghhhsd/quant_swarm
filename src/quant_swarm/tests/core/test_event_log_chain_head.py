"""阶段 1（方案 B）：EventLog 链头缓存测试。

设计纪律（event_log_convergence_plan.md §6.1）：
- 链头 `_chain_head.json` 是「可丢弃的加速结构」，不是事实源；
- 读取/验链不得依赖链头，链头损坏即从段文件重建；
- seq 是派生量、不落盘（本阶段锁定链头契约，seq 契约由阶段 2 测试覆盖）。
"""
import json

import pytest

from quant_swarm.core.event_log import EventLog, ChainVerifier


def _chain_head_path(event_log_path) -> "Path":
    from pathlib import Path
    return Path(event_log_path).parent / "_chain_head.json"


def test_chain_head_written_after_append(tmp_path):
    """append 后链头落盘，latest_event_hash 等于权威链尾哈希。"""
    path = str(tmp_path / "events.jsonl")
    log = EventLog(path)
    log.append("test", {"a": 1})
    log.append("test", {"b": 2})

    head_path = _chain_head_path(path)
    assert head_path.exists(), "append 后应写链头缓存"

    head = json.loads(head_path.read_text(encoding="utf-8"))
    assert head["latest_event_hash"] == log.get_last_hash()


def test_chain_head_is_discardable(tmp_path):
    """删掉链头后，验链仍通过——链头是可丢弃加速结构，不是事实源。"""
    path = str(tmp_path / "events.jsonl")
    log = EventLog(path)
    for i in range(5):
        log.append("test", {"i": i})

    head_path = _chain_head_path(path)
    assert head_path.exists()
    head_path.unlink()

    # 链头没了，验链必须仍通过（真相源在 events.jsonl）
    errors = log.verify_chain_from_file()
    assert not errors, f"删链头后验链应仍通过: {errors[:3]}"


def test_chain_head_rebuilt_after_deletion(tmp_path):
    """删链头后，新 append 或重载应能重建链头。"""
    path = str(tmp_path / "events.jsonl")
    log = EventLog(path)
    log.append("test", {"a": 1})

    head_path = _chain_head_path(path)
    head_path.unlink()
    assert not head_path.exists()

    # 重载：链头应从段文件重建（至少 latest_event_hash 恢复正确）
    log2 = EventLog(path)
    assert log2.get_last_hash() == log.get_last_hash()
    # 触发一次 append，链头应重新落盘
    log2.append("test", {"b": 2})
    assert head_path.exists()
    head = json.loads(head_path.read_text(encoding="utf-8"))
    assert head["latest_event_hash"] == log2.get_last_hash()


def test_chain_head_never_blocking(tmp_path):
    """链头损坏（内容非法）不影响事件流读写与验链。"""
    path = str(tmp_path / "events.jsonl")
    log = EventLog(path)
    log.append("test", {"a": 1})

    head_path = _chain_head_path(path)
    # 写入非法 JSON 模拟链头损坏
    head_path.write_text("{corrupted", encoding="utf-8")

    # 事件流不受影响
    errors = log.verify_chain_from_file()
    assert not errors

    # 新 append 仍正常，并覆盖损坏链头
    log.append("test", {"b": 2})
    head = json.loads(head_path.read_text(encoding="utf-8"))
    assert head["latest_event_hash"] == log.get_last_hash()

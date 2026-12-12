"""
不变核心测试（v3.1 九条纪律）。

1. 深拷贝返回
2. 版本号 + 内容哈希双重锚定
3. 哈希覆盖嵌套结构（顺序无关）
4. 篡改检测（值 + 类型）
5. 逐键 diff（含列表）
6. 类型不匹配检测
7. 列表逐元素 diff
8. 访问可审计
9. 版本校验
"""
import copy

import pytest

from quant_swarm.core.invariant import (
    canonicalize, canonical_json, compute_hash,
    diff, DiffResult, InvariantViolation,
    InvariantVersion, create_version, InvariantRegistry,
)
from quant_swarm.core.config import INVARIANT_CORE


def test_deep_copy(tmp_event_log, ):
    registry = InvariantRegistry(event_log=tmp_event_log)
    core1 = registry.get(log_access=False)
    core2 = registry.get(log_access=False)
    assert core1 is not core2
    assert core1 == core2
    core1["risk_breaker"]["max_drawdown"] = 0.99
    assert core2["risk_breaker"]["max_drawdown"] == 0.20


def test_version_hash(tmp_event_log, ):
    registry = InvariantRegistry(event_log=tmp_event_log)
    assert registry.get_version() == "ic-1.0.0"
    assert len(registry.get_hash()) == 64
    info = registry.get_version_info()
    assert info.version == "ic-1.0.0"
    assert info.content_hash == registry.get_hash()


def test_hash_nested_order():
    core_a = {
        "version": "ic-1.0.0",
        "risk_breaker": {"max_drawdown": 0.20, "max_leverage": 1.0},
        "position_sizing": {"method": "equal", "max_single": 0.1},
    }
    core_b = {
        "position_sizing": {"max_single": 0.1, "method": "equal"},
        "risk_breaker": {"max_leverage": 1.0, "max_drawdown": 0.20},
        "version": "ic-1.0.0",
    }
    assert compute_hash(core_a) == compute_hash(core_b)


def test_hash_list_order():
    core_a = {"funcs": ["ts_mean", "ts_std"]}
    core_b = {"funcs": ["ts_std", "ts_mean"]}
    assert compute_hash(core_a) != compute_hash(core_b)


def test_assert_unchanged_ok(tmp_event_log, ):
    registry = InvariantRegistry(event_log=tmp_event_log)
    candidate = registry.get(log_access=False)
    registry.assert_unchanged(candidate)


def test_assert_unchanged_value_tamper(tmp_event_log, ):
    registry = InvariantRegistry(event_log=tmp_event_log)
    candidate = registry.get(log_access=False)
    candidate["risk_breaker"]["max_leverage"] = 10.0
    with pytest.raises(InvariantViolation) as exc_info:
        registry.assert_unchanged(candidate)
    assert "max_leverage" in str(exc_info.value.diff_result)


def test_assert_unchanged_type_tamper(tmp_event_log, ):
    registry = InvariantRegistry(event_log=tmp_event_log)
    candidate = registry.get(log_access=False)
    candidate["risk_breaker"]["max_drawdown"] = "0.20"
    with pytest.raises(InvariantViolation):
        registry.assert_unchanged(candidate)


def test_diff_list_elements():
    expected = {"funcs": ["ts_mean", "ts_std", "rank"]}
    actual = {"funcs": ["ts_mean", "zscore"]}
    result = diff(expected, actual)
    assert "funcs" in result.changed
    assert result.changed["funcs"]["reason"] == "length_mismatch"


def test_diff_nested():
    expected = {"risk_breaker": {"max_drawdown": 0.20, "max_leverage": 1.0}}
    actual = {"risk_breaker": {"max_drawdown": 0.20, "max_leverage": 10.0}}
    result = diff(expected, actual)
    assert "risk_breaker.max_leverage" in result.changed


def test_diff_missing_extra():
    expected = {"a": 1, "b": 2}
    actual = {"a": 1, "c": 3}
    result = diff(expected, actual)
    assert "b" in result.missing
    assert "c" in result.extra


def test_access_logged(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    registry = InvariantRegistry(event_log=log)
    registry.get(governance_context={"requester": "L0", "round": 3})
    events = log.query("invariant_accessed")
    assert len(events) == 1
    assert events[0].payload["governance_context"]["requester"] == "L0"


def test_violation_logged(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    registry = InvariantRegistry(event_log=log)
    candidate = registry.get(log_access=False)
    candidate["risk_breaker"]["max_leverage"] = 10.0
    with pytest.raises(InvariantViolation):
        registry.assert_unchanged(candidate)
    events = log.query("invariant_violation")
    assert len(events) == 1
    assert events[0].payload["expected_hash"] != events[0].payload["actual_hash"]


def test_version_verify(tmp_event_log, ):
    registry = InvariantRegistry(event_log=tmp_event_log)
    assert registry.verify_version()
    registry._core["risk_breaker"]["max_drawdown"] = 0.99
    assert not registry.verify_version()


def test_get_section(tmp_event_log, ):
    registry = InvariantRegistry(event_log=tmp_event_log)
    rb = registry.get_section("risk_breaker")
    assert "max_drawdown" in rb
    rb["max_drawdown"] = 0.99
    assert registry.get_section("risk_breaker")["max_drawdown"] == 0.20


def test_is_unchanged(tmp_event_log, ):
    registry = InvariantRegistry(event_log=tmp_event_log)
    candidate = registry.get(log_access=False)
    assert registry.is_unchanged(candidate)
    candidate["risk_breaker"]["max_leverage"] = 10.0
    assert not registry.is_unchanged(candidate)


def test_no_absolute_claim():
    import quant_swarm.core.invariant.registry as reg
    doc = reg.__doc__ or ""
    assert "100%" not in doc
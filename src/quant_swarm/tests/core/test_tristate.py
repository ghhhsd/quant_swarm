"""
三态语义测试（v2 §2.5）。

覆盖「类型层不可错误表达」的约束不变量，含负向对照：
1. 三态互斥可判别（is_some / is_missing / is_unavailable）。
2. 缺失/不可用必须带原因，否则拒绝构造（防「静默失效」复活）。
3. unwrap 在非 Some 态抛 TriStateError 且带原因——不是悄悄返回 None。
4. value_or 是调用方显式决定的降级，不吞原因。
5. map_value 透传缺失/不可用，不吞原因。
6. 负向对照：Some(0.0) 是「合法零」≠ Missing（区分合法零与没取到）。
7. 负向对照：Unavailable 与 Missing 是两种不同的缺失（降级 vs 没字段）。
"""
import pytest

from quant_swarm.core.tristate import (
    Some, Missing, Unavailable, TriState,
    some, missing, unavailable,
    is_some, is_missing, is_unavailable,
    unwrap, value_or, map_value, TriStateError,
)


def test_some_holds_value_and_is_truthy():
    x = some(3.14)
    assert is_some(x)
    assert x.value == 3.14
    assert bool(x) is True


def test_missing_is_distinct_and_falsy():
    x = missing("数据源未提供该字段")
    assert is_missing(x)
    assert not is_some(x)
    assert not is_unavailable(x)
    assert bool(x) is False


def test_unavailable_is_distinct_from_missing():
    u = unavailable("FTShare 估值未接入，桩返回空壳")
    m = missing("数据源未提供该字段")
    # 降级（Unavailable）与没字段（Missing）是两种不同态
    assert is_unavailable(u)
    assert is_missing(m)
    assert type(u) is not type(m)


def test_missing_requires_reason():
    # 缺失不带原因 = 静默失效复活，拒绝构造
    with pytest.raises(ValueError):
        missing("")


def test_unavailable_requires_reason():
    with pytest.raises(ValueError):
        unavailable("")


def test_unwrap_returns_value_on_some():
    assert unwrap(some(42)) == 42


def test_unwrap_raises_on_missing_with_reason():
    x = missing("源返回空壳")
    with pytest.raises(TriStateError) as exc:
        unwrap(x)
    assert "源返回空壳" in str(exc.value)
    assert exc.value.state is x


def test_unwrap_raises_on_unavailable_with_reason():
    x = unavailable("桩而非真机")
    with pytest.raises(TriStateError) as exc:
        unwrap(x)
    assert "桩而非真机" in str(exc.value)


def test_value_or_is_explicit_caller_decision():
    assert value_or(some(5), 0) == 5
    assert value_or(missing("没字段"), 0) == 0
    assert value_or(unavailable("未接入"), 0) == 0


def test_map_value_transparently_passes_failure():
    assert map_value(some(2), lambda v: v * 10).value == 20
    m = missing("没字段")
    assert map_value(m, lambda v: v * 10) is m
    u = unavailable("未接入")
    assert map_value(u, lambda v: v * 10) is u


def test_legit_zero_is_some_not_missing():
    # 负向对照：合法零是可辨识的「有值」，不能与「没取到」混淆。
    zero = some(0.0)
    assert is_some(zero)
    assert unwrap(zero) == 0.0
    assert not is_missing(zero)


def test_type_union_annotates_all_three():
    # 类型层面三态都可标注为 TriState[T]
    def f() -> TriState[float]:
        return some(1.0)

    assert is_some(f())

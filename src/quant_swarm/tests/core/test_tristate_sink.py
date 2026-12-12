"""三态下沉中立包 + Panel 三态读取测试（v6.25 续·任务 4）。

1. 三态真实实现下沉到 quant_panel.tristate，主项目 quant_swarm.core.tristate
   是薄 shim 转发——两处 import 得到同一个类（单一真相源，非两套实现）。
2. Panel.get_tri 三态读取：字段缺失 / 全空壳 / 有值三态可区分。
3. 负向对照：空壳字段不得静默参与计算（研究入口 unwrap 显式拒绝）。
"""
import numpy as np
import pytest

from quant_panel import (
    Panel, Some, Missing, TriStateError,
    some, missing, unavailable, unwrap, value_or, is_some, is_missing,
)
from quant_panel.tristate import Some as _P_Some


def test_shim_forwards_same_class():
    """主项目 tristate 是中立包 tristate 的薄 shim，两者是同一个类。"""
    from quant_swarm.core.tristate import Some as _CoreSome
    from quant_swarm.core.tristate import missing as _core_missing
    assert _CoreSome is _P_Some
    assert _core_missing(1) == missing(1)  # 同一实现，值相等


def test_panel_get_tri_distinguishes_three_states():
    p = Panel(
        fields={
            "returns": np.array([[0.01, np.nan], [0.02, 0.03]]),
            "empty": np.full((2, 2), np.nan),
        },
        dates=["d1", "d2"], assets=["a1", "a2"],
        contract_hash="c",
    )
    # 有值
    r = p.get_tri("returns")
    assert is_some(r)
    assert unwrap(r).shape == (2, 2)
    # 全空壳 → Missing
    e = p.get_tri("empty")
    assert is_missing(e)
    # 字段不存在 → Missing
    n = p.get_tri("nope")
    assert is_missing(n)
    assert "不在面板" in n.reason


def test_get_tri_empty_shell_not_some():
    """负向对照：全 NaN 字段是 Missing 而非 Some，unwarp 必抛（不得静默算 0）。"""
    p = Panel(
        fields={"returns": np.full((3, 2), np.nan)},
        dates=["d1", "d2", "d3"], assets=["a1", "a2"],
        contract_hash="c",
    )
    with pytest.raises(TriStateError):
        unwrap(p.get_tri("returns"))


def test_value_or_falls_back_explicitly():
    """value_or 是显式降级（调用方声明 default），不是隐式吞原因。"""
    assert value_or(missing("没字段"), 0.0) == 0.0
    assert value_or(some(3.0), 0.0) == 3.0


def test_missing_requires_reason():
    """负向对照：缺失不带原因 = 又回到静默失效。"""
    with pytest.raises(ValueError):
        missing("")

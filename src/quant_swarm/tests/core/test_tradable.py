"""可交易性掩码测试（v6.23 M1）。"""
import numpy as np
import pytest

from quant_swarm.core.backtest import (
    PanelData, build_tradable_mask, apply_mask_to_positions,
    PositionBuilder,
)


def _make_panel(fields, dates=None, assets=None):
    if dates is None:
        dates = [f"d{i}" for i in range(len(next(iter(fields.values()))))]
    if assets is None:
        assets = [f"a{i}" for i in range(next(iter(fields.values())).shape[1])]
    return PanelData(fields=fields, dates=dates, assets=assets,
                     contract_hash="test")


def test_mask_all_tradable_when_no_anomaly():
    """无异常时，掩码全为可交易。"""
    rng = np.random.default_rng(0)
    T, A = 50, 10
    close = rng.uniform(10, 20, (T, A))
    high = close * 1.02
    low = close * 0.98
    pre_close = close * 0.99
    volume = rng.uniform(1e5, 1e6, (T, A))
    panel = _make_panel({
        "close": close, "high": high, "low": low,
        "pre_close": pre_close, "volume": volume,
    })
    mask = build_tradable_mask(panel)
    assert mask.shape == (T, A)
    assert mask.all()


def test_mask_blocks_nan_close():
    """close 为 NaN 的日期应被屏蔽（无数据/未上市/已退市）。"""
    close = np.ones((20, 5)) * 10.0
    close[3, 2] = np.nan  # 某资产某日无数据
    panel = _make_panel({"close": close})
    mask = build_tradable_mask(panel)
    assert not mask[3, 2]
    assert mask[0, 0]  # 其它位置仍可交易


def test_mask_blocks_one_word_limit_up():
    """一字涨停（high==low 且 +10%）应被屏蔽。"""
    T, A = 30, 4
    close = np.ones((T, A)) * 10.0
    high = np.ones((T, A)) * 11.0
    low = np.ones((T, A)) * 11.0
    pre_close = np.ones((T, A)) * 10.0
    close[:, 0] = 11.0  # 资产 0 涨停到 11（+10%）
    panel = _make_panel({
        "close": close, "high": high, "low": low, "pre_close": pre_close,
    })
    mask = build_tradable_mask(panel)
    # 资产 0 一字涨停，应被屏蔽
    assert not mask[:, 0].any()
    # 其它资产 close=10 但 high=low=11 不一致（异常数据），
    # 这里只验证涨停资产被正确识别
    assert not mask[0, 0]


def test_mask_blocks_suspended_volume():
    """volume 为 0 或 NaN 的停牌日应被屏蔽。"""
    T, A = 20, 3
    close = np.ones((T, A)) * 10.0
    volume = np.ones((T, A)) * 1e5
    volume[5, 1] = 0.0  # 资产 1 第 5 日停牌
    panel = _make_panel({"close": close, "volume": volume})
    mask = build_tradable_mask(panel)
    assert not mask[5, 1]
    assert mask[5, 0]


def test_mask_no_close_field_falls_back_all_tradable():
    """无 close 字段时，退化为全可交易（不抛错）。"""
    panel = _make_panel({"returns": np.ones((10, 3))})
    mask = build_tradable_mask(panel)
    assert mask.all()


def test_apply_mask_zeroes_positions():
    """apply_mask 应把不可交易位置的持仓置 0。"""
    positions = np.ones((5, 4))
    mask = np.ones((5, 4), dtype=bool)
    mask[2, 1] = False
    out = apply_mask_to_positions(positions, mask)
    assert out[2, 1] == 0.0
    assert out[0, 0] == 1.0


def test_apply_mask_batch():
    """apply_mask 支持 (N, T, A) 批量。"""
    positions = np.ones((3, 5, 4))
    mask = np.ones((5, 4), dtype=bool)
    mask[1, 2] = False
    out = apply_mask_to_positions(positions, mask)
    assert out.shape == (3, 5, 4)
    assert np.all(out[:, 1, 2] == 0.0)


def test_position_builder_applies_mask():
    """PositionBuilder 传入 mask 后，不可交易日持仓为 0。"""
    rng = np.random.default_rng(1)
    fv = rng.normal(0, 1, (20, 6))
    mask = np.ones((20, 6), dtype=bool)
    mask[:, 3] = False  # 资产 3 全程不可交易
    pos = PositionBuilder().build(fv, mask=mask)
    assert np.all(pos[:, 3] == 0.0)
    # 其它资产仍有非零持仓
    assert np.any(pos[:, 0] != 0.0)


def test_negative_control_mask_does_not_over_block():
    """负向对照：正常波动（非涨停/停牌）不应被误屏蔽。"""
    rng = np.random.default_rng(2)
    T, A = 100, 8
    pre_close = rng.uniform(10, 30, (T, A))
    # 每日 ±5% 以内波动（远低于涨跌停）
    pct = rng.uniform(-0.05, 0.05, (T, A))
    close = pre_close * (1 + pct)
    high = np.maximum(close, pre_close) * 1.01
    low = np.minimum(close, pre_close) * 0.99
    volume = rng.uniform(1e5, 1e6, (T, A))
    panel = _make_panel({
        "close": close, "high": high, "low": low,
        "pre_close": pre_close, "volume": volume,
    })
    mask = build_tradable_mask(panel)
    assert mask.all()  # 正常数据全部可交易，无一误杀

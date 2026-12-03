"""分层回测测试。"""
import pytest
import numpy as np
from quant_swarm.main_tier.l5_vag.layered_backtest import (
    LayeredBacktestChecker, LayeredBacktestResult,
)


def _make_good_factor():
    """构造有单调性的因子。"""
    rng = np.random.default_rng(42)
    n_days, n_assets = 200, 50
    fv = rng.normal(0, 1, (n_days, n_assets))
    # 检查器用 fr[t+1] 匹配 fv[t]，因此收益需滞后因子一期：
    # fr[t] = 0.02 * fv[t-1] + noise[t]
    fr = 0.02 * fv + rng.normal(0, 0.01, (n_days, n_assets))
    fr = np.roll(fr, 1, axis=0)
    fr[0] = np.nan
    return fv, fr


def _make_noise_factor():
    """构造无信号的因子。"""
    rng = np.random.default_rng(42)
    n_days, n_assets = 200, 50
    fv = rng.normal(0, 1, (n_days, n_assets))
    fr = rng.normal(0, 0.01, (n_days, n_assets))
    return fv, fr


def test_layered_backtest_good_factor():
    fv, fr = _make_good_factor()
    checker = LayeredBacktestChecker()
    result = checker.check(fv, fr)
    assert result.ok
    assert result.monotonicity > 0.6


def test_layered_backtest_noise_factor():
    fv, fr = _make_noise_factor()
    checker = LayeredBacktestChecker()
    result = checker.check(fv, fr)
    assert not result.ok


def test_layered_backtest_insufficient_data():
    fv = np.random.randn(5, 10)
    fr = np.random.randn(5, 10)
    checker = LayeredBacktestChecker()
    result = checker.check(fv, fr)
    assert not result.ok
    assert "样本不足" in result.reason
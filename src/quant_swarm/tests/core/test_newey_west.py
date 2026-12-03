"""Newey-West 检验测试。"""
import pytest
import numpy as np
from quant_swarm.core.stats.newey_west import newey_west_t_test


def test_newey_west_basic():
    rng = np.random.default_rng(42)
    on = rng.normal(0.002, 0.01, 252)
    off = rng.normal(0.001, 0.01, 252)
    result = newey_west_t_test(on, off)
    assert result.n_obs == 252
    assert result.lag > 0
    assert 0 <= result.p_value <= 1


def test_newey_west_insufficient_data():
    result = newey_west_t_test(np.array([0.01]), np.array([0.005]))
    assert result.n_obs == 1
    assert result.p_value == 1.0


def test_newey_west_with_autocorrelation():
    # 构造有自相关的序列
    rng = np.random.default_rng(42)
    n = 500
    eps = rng.normal(0, 0.01, n)
    on = np.zeros(n)
    for i in range(1, n):
        on[i] = 0.5 * on[i - 1] + eps[i]
    off = np.zeros(n)
    result = newey_west_t_test(on, off)
    assert result.lag > 0
    # 有自相关时，标准误应该调整（具体值取决于数据）
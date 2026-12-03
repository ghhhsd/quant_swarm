"""ICIR 加权测试。"""
import pytest
import numpy as np
from quant_swarm.core.portfolio.weighting import compute_weights, WeightingSchemeImpl


def test_icir_weight_sum_to_one():
    """ICIR 权重和为 1。"""
    rng = np.random.default_rng(42)
    factor_returns = [rng.normal(0.001, 0.01, 200) for _ in range(3)]
    weights = compute_weights("icir_weighted", factor_returns, 100, 60)
    assert abs(weights.sum() - 1.0) < 1e-6


def test_icir_penalizes_high_vol():
    """ICIR 惩罚 IC 波动大的因子。"""
    rng = np.random.default_rng(42)
    # 因子 1：稳定正收益
    stable = rng.normal(0.002, 0.005, 200)
    # 因子 2：高波动（均值相同但 std 大）
    volatile = rng.normal(0.002, 0.05, 200)
    weights = compute_weights(
        "icir_weighted", [stable, volatile], 150, 100,
    )
    # 稳定因子的权重应更大
    assert weights[0] > weights[1]


def test_icir_insufficient_data():
    """数据不足时退化为等权。"""
    rng = np.random.default_rng(42)
    short = [rng.normal(0, 0.01, 3) for _ in range(2)]
    weights = compute_weights("icir_weighted", short, 5, 10)
    assert abs(weights[0] - weights[1]) < 1e-6
"""组合约束测试。"""
import pytest
import numpy as np
from quant_swarm.core.portfolio.constraints import PortfolioConstrainer


def test_single_position_constraint():
    """单票上限被约束。"""
    positions = np.array([[0.5, 0.3, 0.2]])  # 第一票 0.5 超限
    constrainer = PortfolioConstrainer(max_single_position=0.1)
    result = constrainer.apply(positions)
    assert result.ok
    assert result.single_position_violations > 0
    # 所有元素都在上限内
    assert np.all(np.abs(result.positions) <= 0.1 + 1e-6)


def test_turnover_constraint():
    """换手上限被约束。"""
    prev = np.array([[0.25, 0.25, 0.25, 0.25]])
    new = np.array([[0.7, 0.1, 0.1, 0.1]])  # 换手很大
    constrainer = PortfolioConstrainer(
        max_single_position=1.0, max_turnover=0.3,
    )
    result = constrainer.apply(new, prev_positions=prev)
    assert result.turnover_scaled


def test_no_violation():
    """无违规时不改变。"""
    positions = np.array([[0.25, 0.25, 0.25, 0.25]])
    constrainer = PortfolioConstrainer(max_single_position=0.5)
    result = constrainer.apply(positions)
    assert result.single_position_violations == 0
    assert np.allclose(result.positions, positions)
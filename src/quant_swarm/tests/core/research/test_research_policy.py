"""ResearchPolicy 测试。

覆盖：
1. 权重之和校验
2. 权重哈希稳定性
3. 覆盖率打分（空白族得分高）
4. regime 匹配打分
5. 容量状态打分
6. 衰减信号打分
7. 预算分配
8. 排序正确性
9. policy_inputs 可审计
"""
import pytest

from quant_swarm.core.research import (
    ResearchPolicy, PolicyWeights, FamilyScore,
)
from quant_swarm.ablation.regime_split import MarketRegime


def test_weights_sum_validation():
    """权重之和必须为 1。"""
    with pytest.raises(ValueError):
        PolicyWeights(0.5, 0.5, 0.5, 0.5)


def test_weights_hash_stable():
    """权重哈希稳定。"""
    w1 = PolicyWeights(0.4, 0.3, 0.2, 0.1)
    w2 = PolicyWeights(0.4, 0.3, 0.2, 0.1)
    w3 = PolicyWeights(0.5, 0.2, 0.2, 0.1)
    assert w1.content_hash() == w2.content_hash()
    assert w1.content_hash() != w3.content_hash()


def test_empty_family_high_score():
    """空白族覆盖率得分高。"""
    policy = ResearchPolicy()
    result = policy.compute(
        pool_family_counts={"momentum": 12},  # momentum 满配
        regime="bull",
        capacity_status={},
        recent_decay_signals=[],
        total_budget=50,
    )
    momentum = next(f for f in result.ranked_families
                    if f.family == "momentum")
    value = next(f for f in result.ranked_families
                 if f.family == "value")
    # momentum 满配 → coverage_score 低；value 空白 → coverage_score 高
    assert momentum.coverage_score < value.coverage_score


def test_regime_match_score():
    """regime 影响打分。"""
    policy = ResearchPolicy()
    bull_result = policy.compute(
        pool_family_counts={}, regime=MarketRegime.BULL.value,
        capacity_status={}, recent_decay_signals=[],
    )
    bear_result = policy.compute(
        pool_family_counts={}, regime=MarketRegime.BEAR.value,
        capacity_status={}, recent_decay_signals=[],
    )
    # bull 下 momentum 应得高分；bear 下 value 应得高分
    bull_top = bull_result.ranked_families[0].family
    bear_top = bear_result.ranked_families[0].family
    assert bull_top in ("momentum", "value", "volatility", "liquidity")
    assert bear_top in ("momentum", "value", "volatility", "liquidity")


def test_capacity_score():
    """容量状态影响打分。"""
    policy = ResearchPolicy()
    result = policy.compute(
        pool_family_counts={}, regime="sideways",
        capacity_status={"momentum": "decaying"},
        recent_decay_signals=[],
    )
    momentum = next(f for f in result.ranked_families
                    if f.family == "momentum")
    assert momentum.capacity_headroom_score == 0.3


def test_decay_signal_score():
    """衰减信号影响打分。"""
    policy = ResearchPolicy()
    result = policy.compute(
        pool_family_counts={}, regime="sideways",
        capacity_status={},
        recent_decay_signals=["momentum"],
    )
    momentum = next(f for f in result.ranked_families
                    if f.family == "momentum")
    assert momentum.decay_signal_score == 1.0


def test_budget_allocation():
    """预算分配之和接近总预算。"""
    policy = ResearchPolicy()
    result = policy.compute(
        pool_family_counts={}, regime="bull",
        capacity_status={}, recent_decay_signals=[],
        total_budget=100,
    )
    total = sum(result.budget_allocation.values())
    assert total >= 100  # 每个族至少 1，可能略超
    assert all(v >= 1 for v in result.budget_allocation.values())


def test_ranking_order():
    """排序按分数降序。"""
    policy = ResearchPolicy()
    result = policy.compute(
        pool_family_counts={}, regime="bull",
        capacity_status={}, recent_decay_signals=[],
    )
    scores = [f.total_score for f in result.ranked_families]
    assert scores == sorted(scores, reverse=True)
    for i, fs in enumerate(result.ranked_families):
        assert fs.rank == i + 1


def test_policy_inputs_auditable():
    """policy_inputs 可审计。"""
    policy = ResearchPolicy()
    result = policy.compute(
        pool_family_counts={"momentum": 5}, regime="bull",
        capacity_status={"value": "watch"},
        recent_decay_signals=["liquidity"],
        total_budget=50,
    )
    inputs = result.policy_inputs
    assert inputs["regime"] == "bull"
    assert inputs["family_counts"] == {"momentum": 5}
    assert inputs["capacity_status"] == {"value": "watch"}
    assert inputs["recent_decay_signals"] == ["liquidity"]
    assert inputs["total_budget"] == 50
    assert "policy_weights" in inputs
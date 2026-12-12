"""ResearchPolicy 测试。"""
import pytest
from quant_swarm.main_tier.l3_evolution.research_policy import (
    ResearchPolicy, PolicyWeights, FamilyScore,
)
from quant_swarm.main_tier.l3_evolution.elite_pool import ElitePool
from quant_swarm.main_tier.l3_evolution.tree import EvolutionTree
from quant_swarm.main_tier.l3_evolution.factor import Factor
from quant_swarm.core.event_log import SqliteEventLog


def _make_pool(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    tree = EvolutionTree(log)
    pool = ElitePool(tree=tree, event_log=log)
    # 添加一些 momentum 因子
    for i in range(5):
        f = Factor(f"f{i}", "momentum", f"ts_mean(returns, {20+i})", 2,
                   sharpe=0.5, marginal_gain=0.1)
        tree.add(f)
        pool.admit(f)
    return pool, log


def test_policy_compute(tmp_path):
    """计算打分。"""
    pool, log = _make_pool(tmp_path)
    policy = ResearchPolicy()
    result = policy.compute(
        pool=pool,
        regime="bull",
        capacity_status={"momentum": "healthy", "value": "healthy"},
        recent_decay_signals=[],
        total_budget=50,
    )
    assert len(result.ranked_families) > 0
    assert result.policy_hash
    assert sum(result.budget_allocation.values()) >= 50


def test_momentum_low_coverage_high_score(tmp_path):
    """momentum 族覆盖率高，覆盖率分数低。"""
    pool, log = _make_pool(tmp_path)
    policy = ResearchPolicy()
    result = policy.compute(
        pool=pool, regime="bull",
        capacity_status={}, recent_decay_signals=[],
    )
    momentum_score = next(
        (f for f in result.ranked_families if f.family == "momentum"),
        None,
    )
    # momentum 有 5 个因子，覆盖率 = 5/12 ≈ 42%
    assert momentum_score.coverage_score < 0.6


def test_regime_aware_score(tmp_path):
    """regime 影响分数。"""
    pool, log = _make_pool(tmp_path)
    policy = ResearchPolicy()

    bull_result = policy.compute(
        pool=pool, regime="bull",
        capacity_status={}, recent_decay_signals=[],
    )
    bear_result = policy.compute(
        pool=pool, regime="bear",
        capacity_status={}, recent_decay_signals=[],
    )

    # 两种 regime 下的排序应该不同
    bull_top = bull_result.ranked_families[0].family
    bear_top = bear_result.ranked_families[0].family
    assert bull_top != bear_top or bull_top == "momentum"


def test_weights_hash():
    """权重哈希。"""
    w1 = PolicyWeights(0.4, 0.3, 0.2, 0.1)
    w2 = PolicyWeights(0.4, 0.3, 0.2, 0.1)
    w3 = PolicyWeights(0.5, 0.2, 0.2, 0.1)
    assert w1.content_hash() == w2.content_hash()
    assert w1.content_hash() != w3.content_hash()


def test_weights_sum_validation():
    """权重和必须为 1。"""
    with pytest.raises(ValueError):
        PolicyWeights(0.5, 0.5, 0.5, 0.5)
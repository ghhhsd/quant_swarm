"""
功效预算测试。

1. 预算事前声明
2. 二次声明被拒
3. 效应量三档
4. required_batches 推导
"""
import pytest

from quant_swarm.ablation import (
    EfficacyBudget, EfficacyBudgetRegistry, BudgetViolation,
    EffectSize, classify_effect_size,
)
from quant_swarm.core.event_log import SqliteEventLog


def test_effect_size_classification():
    assert classify_effect_size(0.20) == EffectSize.LARGE
    assert classify_effect_size(0.15) == EffectSize.LARGE
    assert classify_effect_size(0.10) == EffectSize.MEDIUM
    assert classify_effect_size(0.05) == EffectSize.MEDIUM
    assert classify_effect_size(0.03) == EffectSize.SMALL


def test_required_batches():
    large = EfficacyBudget(layer="test", mde=0.15, n_batches_min=4)
    medium = EfficacyBudget(layer="test", mde=0.08, n_batches_min=4)
    small = EfficacyBudget(layer="test", mde=0.03, n_batches_min=4)
    assert small.required_batches() > medium.required_batches() > large.required_batches()


def test_budget_declare_once(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    registry = EfficacyBudgetRegistry(log)
    budget = EfficacyBudget(layer="test", mde=0.15)
    committed = registry.declare(budget)
    assert committed.commit_hash
    assert registry.is_declared("test")
    with pytest.raises(BudgetViolation):
        registry.declare(budget)


def test_budget_validation():
    with pytest.raises(ValueError):
        EfficacyBudget(layer="test", mde=0.0)
    with pytest.raises(ValueError):
        EfficacyBudget(layer="test", mde=0.15, power=1.5)

def test_mde_derivation_required():
    """mde_derivation 为空被拒。"""
    with pytest.raises(ValueError) as exc_info:
        EfficacyBudget(layer="test", mde=0.15, mde_derivation="")
    assert "mde_derivation" in str(exc_info.value)


def test_mde_derivation_whitespace_rejected():
    """mde_derivation 只有空白被拒。"""
    with pytest.raises(ValueError):
        EfficacyBudget(layer="test", mde=0.15, mde_derivation="   ")


def test_valid_budget():
    """合法预算。"""
    budget = EfficacyBudget(
        layer="test", mde=0.15,
        mde_derivation="从历史数据反推：成本后 Sharpe 通常低 30-50%",
    )
    assert budget.mde_derivation
    assert budget.effect_size == "large"
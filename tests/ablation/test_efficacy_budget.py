"""
功效预算测试。

1. 预算事前声明
2. 二次声明被拒
3. 效应量三档
4. required_batches 推导
"""
import pytest

from ablation import (
    EfficacyBudget, EfficacyBudgetRegistry, BudgetViolation,
    EffectSize, MarketRegime, classify_effect_size,
)
from core.event_log import EventLog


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
    log = EventLog(str(tmp_path / "events.jsonl"))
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
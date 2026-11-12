"""
实际功效测试。
"""
import pytest
import numpy as np

from ablation import (
    EfficacyBudget, PowerAnalyzer, MarketRegime,
)


def _make_budget(mde=0.15):
    return EfficacyBudget(layer="test", mde=mde, n_batches_min=4)


def test_power_analyzer_strong():
    analyzer = PowerAnalyzer()
    budget = _make_budget(mde=0.15)
    rng = np.random.default_rng(42)
    on_sharpes = list(rng.normal(0.5, 0.1, 30))
    off_sharpes = list(rng.normal(0.3, 0.1, 30))
    result = analyzer.analyze(budget, on_sharpes, off_sharpes)
    assert result.observed_effect > 0.15
    assert result.evidence_strength == "strong"


def test_power_analyzer_weak():
    analyzer = PowerAnalyzer()
    budget = _make_budget(mde=0.15)
    rng = np.random.default_rng(42)
    on_sharpes = list(rng.normal(0.31, 0.1, 5))
    off_sharpes = list(rng.normal(0.30, 0.1, 5))
    result = analyzer.analyze(budget, on_sharpes, off_sharpes)
    assert result.evidence_strength == "weak"


def test_power_analyzer_empty():
    analyzer = PowerAnalyzer()
    budget = _make_budget()
    result = analyzer.analyze(budget, [], [])
    assert result.evidence_strength == "weak"
    assert "样本不足" in result.note
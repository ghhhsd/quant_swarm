"""
实际功效测试。
"""
import pytest
import numpy as np

from qkernel.ablation.efficacy_budget import EfficacyBudget, MarketRegime
from qkernel.ablation.power_analysis import PowerAnalyzer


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


def test_winsorized_power_resists_outlier_batch():
    """v5.12 续：极端批次不应把 pooled_sd 撑爆、导致功效塌陷。

    真实数据 OOS 批次少（~12）且因子夏普跨批次波动大，末批可能出现
    +11/-3 的极端夏普。winsorize 后 pooled_sd 应显著小于原始 sd，
    observed_power 不被单个异常批次摧毁。
    """
    from qkernel.ablation.power_analysis import _winsorized_var

    on = np.array([0.5, 0.4, 0.3, 0.6, 0.45, 1.0, 0.7, 0.7, 1.1, -0.6, -0.7, 11.57])
    off = np.array([0.45, 0.17, 0.03, 0.27, 0.25, 0.76, 0.5, 0.42, 0.6, -1.7, -3.3, 1.9])

    raw_sd = np.sqrt((on.var(ddof=1) + off.var(ddof=1)) / 2)
    win_sd = np.sqrt((_winsorized_var(on) + _winsorized_var(off)) / 2)
    assert win_sd < raw_sd, "winsorize 应降低对极端批次的敏感度"

    # 去掉末批极端值后的"真值"sd 应与 winsorize 结果接近
    on_clean = on[:-1]
    off_clean = off[:-1]
    clean_sd = np.sqrt((on_clean.var(ddof=1) + off_clean.var(ddof=1)) / 2)
    assert win_sd < clean_sd * 2.5, "winsorize 不应过度压缩真实波动"
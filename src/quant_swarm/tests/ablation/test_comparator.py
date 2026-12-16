"""
开/关比较器测试。
"""
import pytest
import numpy as np

from qkernel.ablation.efficacy_budget import EfficacyBudget, MarketRegime
from qkernel.portfolio import PortfolioConfig
from qkernel.ablation.layer_switch import LayerSwitch, identity_filter
from qagents.ablation.comparator import AblationComparator
from qkernel.ablation.regime_split import classify_market_regimes
from qdata import generate_synthetic_data
from qdata import PanelBuilder


def _make_comparator(tmp_path, weighting="equal"):
    df = generate_synthetic_data(800, 20, seed=42)
    panel = PanelBuilder().build(df)
    config = PortfolioConfig(weighting=weighting)
    comp = AblationComparator(
        panel=panel, portfolio_config=config,
        oos_train_window=300, oos_window=100, oos_step=50,
    )
    return comp, panel


def _make_budget(layer="test", mde=0.15):
    return EfficacyBudget(
        layer=layer, mde=mde, n_batches_min=4,
    )


def test_comparator_runs(tmp_path):
    comp, panel = _make_comparator(tmp_path)
    budget = _make_budget()
    all_codes = [
        "ts_mean(returns, 20) - ts_mean(returns, 60)",
        "ts_std(returns, 20)",
        "1.0 / pe_ratio",
    ]
    switch = LayerSwitch(
        layer_name="test",
        on_filter=lambda xs: xs[:2],
        off_filter=identity_filter,
    )
    result = comp.compare(
        budget=budget, layer_switch=switch,
        all_candidates=all_codes, code_extractor=lambda c: c,
    )
    assert len(result.batches) >= 1
    assert result.evidence_strength in ("strong", "weak")


def test_comparator_same_config(tmp_path):
    comp, panel = _make_comparator(tmp_path, weighting="equal")
    budget = _make_budget()
    all_codes = ["ts_mean(returns, 20)", "1.0 / pe_ratio"]
    switch = LayerSwitch(
        layer_name="test",
        on_filter=lambda xs: xs[:1],
        off_filter=identity_filter,
    )
    result = comp.compare(
        budget=budget, layer_switch=switch,
        all_candidates=all_codes, code_extractor=lambda c: c,
    )
    assert result.portfolio_config["weighting"] == "equal"


def test_comparator_regime_split(tmp_path):
    comp, panel = _make_comparator(tmp_path)
    budget = _make_budget()
    all_codes = [
        "ts_mean(returns, 20) - ts_mean(returns, 60)",
        "ts_std(returns, 20)",
    ]
    switch = LayerSwitch(
        layer_name="test",
        on_filter=lambda xs: xs[:1],
        off_filter=identity_filter,
    )
    market_returns = panel.get("returns").mean(axis=1)
    regimes = classify_market_regimes(market_returns, window=20)
    result = comp.compare(
        budget=budget, layer_switch=switch,
        all_candidates=all_codes, code_extractor=lambda c: c,
        regimes=regimes,
    )
    assert len(result.by_regime) >= 1
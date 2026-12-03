"""组合层测试。"""
import numpy as np
import pytest

from quant_swarm.core.data import generate_synthetic_data
from quant_swarm.core.backtest import PanelBuilder
from quant_swarm.core.portfolio import (
    PortfolioConfig, PortfolioBuilder, BatchPortfolioBuilder,
    compute_turnover,
)


def _make_panel(n_days=500, n_assets=20):
    df = generate_synthetic_data(n_days, n_assets, seed=42)
    return PanelBuilder().build(df)


def test_portfolio_build():
    panel = _make_panel()
    config = PortfolioConfig(weighting="equal")
    builder = PortfolioBuilder(panel, config)
    codes = [
        "ts_mean(returns, 20) - ts_mean(returns, 60)",
        "ts_std(returns, 20)",
        "1.0 / pe_ratio",
    ]
    result = builder.build(codes)
    assert result.n_factors == 3
    assert result.n_obs > 0


def test_portfolio_weighting():
    panel = _make_panel()
    codes = ["ts_mean(returns, 20)", "1.0 / pe_ratio"]
    results = {}
    for scheme in ["equal", "ic_weighted", "risk_parity"]:
        config = PortfolioConfig(weighting=scheme)
        builder = PortfolioBuilder(panel, config)
        results[scheme] = builder.build(codes)
    for scheme, r in results.items():
        assert r.weighting == scheme


def test_portfolio_frozen_config():
    config = PortfolioConfig()
    with pytest.raises(Exception):
        config.weighting = "ic_weighted"


def test_portfolio_turnover_offset():
    panel = _make_panel()
    config = PortfolioConfig(weighting="equal")
    builder = PortfolioBuilder(panel, config)
    codes = [
        "ts_mean(returns, 20)",
        "ts_mean(returns, 20) * -1.0",
    ]
    result = builder.build(codes)
    assert result.offset_ratio >= 0


def test_portfolio_oos_slice():
    panel = _make_panel(n_days=500)
    config = PortfolioConfig()
    builder = PortfolioBuilder(panel, config)
    codes = ["ts_mean(returns, 20)"]
    full = builder.build(codes, oos_start=0, oos_end=500)
    sliced = builder.build(codes, oos_start=200, oos_end=400)
    assert sliced.n_obs < full.n_obs


def test_portfolio_cost():
    panel = _make_panel()
    codes = ["ts_mean(returns, 20)"]
    base_config = PortfolioConfig(cost_scenario="base")
    base_result = PortfolioBuilder(panel, base_config).build(codes)
    stress_config = PortfolioConfig(cost_scenario="stress_100")
    stress_result = PortfolioBuilder(panel, stress_config).build(codes)
    assert stress_result.net_sharpe < base_result.net_sharpe


def test_portfolio_batch():
    panel = _make_panel(n_days=800)
    config = PortfolioConfig()
    builder = BatchPortfolioBuilder(panel, config)
    codes = ["ts_mean(returns, 20) - ts_mean(returns, 60)"]
    summary = builder.build(codes, train_window=300,
                            oos_window=100, step=50)
    assert summary.n_batches > 0
    assert summary.mean_net_sharpe() is not None


def test_portfolio_result_serializable():
    panel = _make_panel()
    config = PortfolioConfig()
    builder = PortfolioBuilder(panel, config)
    result = builder.build(["ts_mean(returns, 20)"])
    d = result.to_dict()
    assert "net_sharpe" in d
    assert "offset_ratio" in d


def test_portfolio_empty():
    panel = _make_panel()
    config = PortfolioConfig()
    builder = PortfolioBuilder(panel, config)
    result = builder.build([])
    assert result.n_factors == 0
    assert result.net_sharpe == 0.0


def test_portfolio_config_validation():
    with pytest.raises(ValueError):
        PortfolioConfig(weighting="unknown")
    with pytest.raises(ValueError):
        PortfolioConfig(long_threshold=-1.0, short_threshold=1.0)
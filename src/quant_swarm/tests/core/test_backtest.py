"""向量化回测测试。"""
import numpy as np
import pytest

from quant_swarm.core.data import generate_synthetic_data
from quant_swarm.core.backtest import (
    PanelBuilder, PanelData, FactorEvaluator,
    PositionBuilder, BatchBacktester,
    generate_oos_batches,
)


def _make_panel(n_days=200, n_assets=20):
    df = generate_synthetic_data(n_days, n_assets, seed=42)
    return PanelBuilder().build(df)


def test_panel_build():
    panel = _make_panel()
    assert panel.shape() == (200, 20)
    assert "returns" in panel.fields
    assert len(panel.dates) == 200
    assert len(panel.assets) == 20


def test_panel_slice():
    panel = _make_panel()
    sliced = panel.slice(50, 150)
    assert sliced.shape() == (100, 20)
    assert len(sliced.dates) == 100


def test_factor_eval():
    panel = _make_panel()
    evaluator = FactorEvaluator(panel)
    fv = evaluator.evaluate("ts_mean(returns, 20)")
    assert fv.shape == (200, 20)
    assert np.all(np.isnan(fv[:19]))
    assert not np.all(np.isnan(fv[20:]))
    expected = panel.fields["returns"][:20].mean(axis=0)
    assert np.allclose(fv[19], expected)


def test_factor_eval_batch():
    panel = _make_panel()
    evaluator = FactorEvaluator(panel)
    codes = [
        "ts_mean(returns, 20)",
        "ts_std(returns, 20)",
        "1.0 / pe_ratio",
    ]
    tensor = evaluator.evaluate_batch(codes)
    assert tensor.shape == (3, 200, 20)


def test_position_build():
    panel = _make_panel()
    evaluator = FactorEvaluator(panel)
    fv = evaluator.evaluate("ts_mean(returns, 20)")
    pos = PositionBuilder().build(fv)
    assert pos.shape == (200, 20)
    assert np.all(np.abs(pos) <= 1.0 + 1e-9)


def test_batch_backtest():
    panel = _make_panel()
    backtester = BatchBacktester(panel)
    codes = [
        "ts_mean(returns, 20) - ts_mean(returns, 60)",
        "ts_std(returns, 20)",
        "1.0 / pe_ratio",
    ]
    result = backtester.backtest(codes)
    assert result.n_factors == 3
    assert len(result.results) == 3


def test_oos_batches():
    batches = generate_oos_batches(
        n_obs=1000, train_window=300, oos_window=100, step=50,
    )
    assert len(batches) > 0
    for b in batches:
        assert b.oos_end > b.oos_start


def test_oos_backtest():
    panel = _make_panel(n_days=500)
    backtester = BatchBacktester(panel)
    batches = generate_oos_batches(
        n_obs=500, train_window=200, oos_window=100, step=50,
    )
    code = "ts_mean(returns, 20) - ts_mean(returns, 60)"
    results = []
    for batch in batches:
        result = backtester.backtest(
            [code], oos_start=batch.oos_start, oos_end=batch.oos_end,
        )
        results.append(result.results[0].net_sharpe)
    assert len(results) == len(batches)


def test_cost_integration():
    panel = _make_panel()
    base_bt = BatchBacktester(panel, cost_scenario="base")
    base_result = base_bt.backtest(["ts_mean(returns, 20)"])
    stress_bt = BatchBacktester(panel, cost_scenario="stress_100")
    stress_result = stress_bt.backtest(["ts_mean(returns, 20)"])
    assert stress_result.results[0].net_sharpe < base_result.results[0].net_sharpe
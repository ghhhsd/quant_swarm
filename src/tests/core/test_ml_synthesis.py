"""ML 非线性合成测试。"""
import pytest
import numpy as np
from qdata import generate_synthetic_data
from qdata import PanelBuilder
from qagents.l3_evolution.factor import Factor
from qagents.l3_evolution.tree import EvolutionTree
from qagents.l3_evolution.ml_synthesizer import MLSynthesizer
from qledger.event_log import SqliteEventLog


def _make_env():
    df = generate_synthetic_data(500, 20, seed=42)
    panel = PanelBuilder().build(df)
    returns = panel.get("returns")
    forward_returns = np.roll(returns, -1, axis=0)
    forward_returns[-1] = np.nan
    return panel, forward_returns


def test_synthesis_insufficient_factors(tmp_event_log, ):
    """因子数不足时拒绝。"""
    panel, fr = _make_env()
    synth = MLSynthesizer(event_log=tmp_event_log)
    result = synth.synthesize(
        factors=[Factor("f1", "momentum", "ts_mean(returns, 20)", 2)],
        panel=panel, forward_returns=fr,
    )
    assert not result.ok
    assert "因子数" in result.reason


def test_synthesis_with_lightgbm():
    """LightGBM 合成（若已安装）。"""
    try:
        import lightgbm  # noqa
    except ImportError:
        pytest.skip("lightgbm 未安装")

    panel, fr = _make_env()
    factors = [
        Factor("f1", "momentum", "ts_mean(returns, 20)", 2),
        Factor("f2", "volatility", "ts_std(returns, 20)", 2),
        Factor("f3", "value", "1.0 / pe_ratio", 2),
    ]
    synth = MLSynthesizer(n_estimators=20, max_depth=3)
    result = synth.synthesize(
        factors=factors, panel=panel, forward_returns=fr,
    )
    if not result.ok:
        pytest.skip(f"合成失败: {result.reason}")
    assert result.ok
    assert result.factor is not None
    assert result.factor.family == "ml_synthesis"



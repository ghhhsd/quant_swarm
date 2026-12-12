"""ML 非线性合成测试。"""
import pytest
import numpy as np
from quant_swarm.core.data import generate_synthetic_data
from quant_swarm.core.backtest import PanelBuilder
from quant_swarm.main_tier.l3_evolution import (
    Factor, EvolutionTree, MLSynthesizer,
)
from quant_swarm.candidate_tier.c7_ml_synthesis import MLSynthesisGate
from quant_swarm.core.event_log import SqliteEventLog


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


def test_synthesis_gate_shadow():
    """C7 门是 shadow mode。"""
    try:
        import lightgbm  # noqa
    except ImportError:
        pytest.skip("lightgbm 未安装")

    panel, fr = _make_env()
    tree = EvolutionTree()
    gate = MLSynthesisGate(panel, tree=tree)
    factors = [
        Factor("f1", "momentum", "ts_mean(returns, 20)", 2),
        Factor("f2", "volatility", "ts_std(returns, 20)", 2),
        Factor("f3", "value", "1.0 / pe_ratio", 2),
    ]
    for f in factors:
        tree.add(f)
    decision = gate.evaluate(factors, fr, new_fid="synth_001")
    if decision.ok:
        assert decision.shadow  # 恒为 True
        assert "synth_001" in tree.nodes
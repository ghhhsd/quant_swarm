"""
C5.5 实盘经济性测试。

1. 三档场景
2. 容量曲线
3. 容量档位
4. 衰减监控
5. stress_100 判定
6. 诚实标注
7. shadow mode
8. shadow 汇总
"""
import pytest
import numpy as np

from quant_swarm.candidate_tier.c5_5_economic import (
    CostScenarioName, get_scenario, all_scenarios,
    CapacityEstimator, CapacityTier, CapacityCurve,
    DecayMonitor, DecayStatus,
    EconomicGate,
)
from quant_swarm.core.data import generate_synthetic_data
from quant_swarm.core.backtest import PanelBuilder
from quant_swarm.core.event_log import SqliteEventLog


def _make_gate(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    df = generate_synthetic_data(300, 50, seed=42)
    panel = PanelBuilder().build(df)
    gate = EconomicGate(panel, min_stress_sharpe=0.1,
                        min_sharpe_threshold=0.3, event_log=log)
    return gate, panel, log


def test_three_scenarios():
    scenarios = all_scenarios()
    assert len(scenarios) == 3
    assert scenarios["base"].impact_stress == 1.0
    assert scenarios["stress_100"].impact_stress == 2.0


def test_capacity_curve():
    curve = CapacityCurve(
        base_sharpe=0.8, capacity_half_life=5e7, decay_exponent=0.5)
    s_small = curve.sharpe_at(1e7)
    s_medium = curve.sharpe_at(1e8)
    s_large = curve.sharpe_at(1e9)
    assert s_small > s_medium > s_large


def test_capacity_tier():
    est = CapacityEstimator(min_sharpe_threshold=0.3)
    r = est.estimate(base_sharpe=1.5, capacity_half_life=1e8)
    assert r.tier == CapacityTier.TIER_LARGE
    r = est.estimate(base_sharpe=0.2)
    assert r.tier == CapacityTier.TIER_REJECT


def test_decay_monitor_healthy():
    log = SqliteEventLog(":memory:")
    monitor = DecayMonitor(ic_threshold=0.0, n_periods_below_zero=3,
                           event_log=log)
    ic = np.array([0.05, 0.04, 0.03, 0.02, 0.01])
    result = monitor.check("f1", ic, monitor_frequency_days=30)
    assert result.status == DecayStatus.HEALTHY


def test_decay_monitor_decayed():
    log = SqliteEventLog(":memory:")
    monitor = DecayMonitor(ic_threshold=0.0, n_periods_below_zero=3,
                           event_log=log)
    ic = np.array([-0.01, -0.02, -0.03, -0.01])
    result = monitor.check("f1", ic, monitor_frequency_days=30)
    assert result.status == DecayStatus.DECAYED
    assert len(log.query("decay_event")) == 1


def test_economic_gate_shadow(tmp_path):
    gate, panel, log = _make_gate(tmp_path)
    decision = gate.evaluate("f1", "ts_mean(returns, 20)")
    assert decision.shadow
    assert len(log.query("economic_shadow_decision")) == 1


def test_stress_100_judgment(tmp_path):
    gate, panel, _ = _make_gate(tmp_path)
    decision = gate.evaluate("f1", "ts_mean(returns, 20)")
    s_base = decision.scenario_sharpes["base"].net_sharpe
    s_100 = decision.scenario_sharpes["stress_100"].net_sharpe
    assert s_base >= s_100


def test_residual_optimism_note(tmp_path):
    gate, panel, _ = _make_gate(tmp_path)
    decision = gate.evaluate("f1", "ts_mean(returns, 20)")
    assert "一阶修正" in decision.residual_optimism_note
    assert "不消除" in decision.residual_optimism_note


def test_shadow_summary(tmp_path):
    gate, panel, _ = _make_gate(tmp_path)
    decisions = [
        gate.evaluate("f1", "ts_mean(returns, 20)"),
        gate.evaluate("f2", "1.0 / pe_ratio"),
        gate.evaluate("f3", "ts_std(returns, 20)"),
    ]
    summary = gate.shadow_summary(decisions)
    assert summary["n_total"] == 3
    assert "tier_breakdown" in summary
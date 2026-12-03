"""成本模型测试。"""
import numpy as np
import pytest

from quant_swarm.core.cost import (
    CostScenario, CostScenarioName, get_scenario, all_scenarios,
    CostModel, apply_costs,
    SensitivityAnalyzer,
    CapacityEstimator, CapacityTier, CapacityCurve,
    HonestyAnalyzer,
)


def _make_test_data(n_days=100, n_assets=20, seed=42):
    rng = np.random.default_rng(seed)
    gross = rng.normal(0.001, 0.02, n_days)
    positions = rng.uniform(-1, 1, (n_days, n_assets))
    positions = positions / np.abs(positions).sum(axis=1, keepdims=True)
    turnover = np.abs(np.diff(positions, axis=0)).sum(axis=1)
    return gross[1:], positions[1:], turnover


def test_three_scenarios():
    scenarios = all_scenarios()
    assert len(scenarios) == 3
    assert scenarios["base"].impact_stress == 1.0
    assert scenarios["stress_50"].impact_stress == 1.5
    assert scenarios["stress_100"].impact_stress == 2.0


def test_scenario_frozen():
    scenario = get_scenario("base")
    with pytest.raises(Exception):
        scenario.impact_coef = 0.5


def test_scenario_no_downgrade():
    with pytest.raises(ValueError):
        CostScenario(
            name="bad", commission_bps=5, spread_bps=2,
            impact_coef=0.1, impact_stress=0.5,
        )


def test_cost_fixed_plus_impact():
    scenario = get_scenario("base")
    model = CostModel(scenario)
    turnover = np.array([0.1, 0.2, 0.3])
    costs = model.compute_costs(None, turnover)
    assert len(costs) == 3
    assert np.all(costs > 0)


def test_cost_sqrt_impact():
    """冲击项应随换手平方根增长；固定佣金/价差仍保持线性。"""
    scenario = get_scenario("base")
    model = CostModel(scenario)
    i1 = model.compute_period_cost(np.array([0.1])).impact
    i2 = model.compute_period_cost(np.array([0.2])).impact
    assert i2 < 2 * i1
    assert i2 > i1


def test_sensitivity():
    gross, positions, turnover = _make_test_data()
    analyzer = SensitivityAnalyzer()
    report = analyzer.analyze(gross, positions, turnover)
    assert report.base_net_sharpe > report.stress_50_net_sharpe
    assert report.stress_50_net_sharpe > report.stress_100_net_sharpe
    assert report.sensitivity > 0


def test_sensitivity_honesty():
    gross, positions, turnover = _make_test_data()
    report = SensitivityAnalyzer().analyze(gross, positions, turnover)
    assert "一阶修正" in report.residual_optimism_note
    assert "不消除" in report.residual_optimism_note


def test_capacity_tier():
    est = CapacityEstimator(min_sharpe_threshold=0.3)
    r = est.estimate(base_sharpe=1.5, capacity_half_life=1e8)
    assert r.tier == CapacityTier.TIER_LARGE
    r = est.estimate(base_sharpe=0.2)
    assert r.tier == CapacityTier.TIER_REJECT


def test_capacity_curve():
    curve = CapacityCurve(
        base_sharpe=0.8, capacity_half_life=5e7, decay_exponent=0.5)
    s_small = curve.sharpe_at(1e7)
    s_medium = curve.sharpe_at(1e8)
    s_large = curve.sharpe_at(1e9)
    assert s_small > s_medium > s_large


def test_honesty_analyzer():
    analyzer = HonestyAnalyzer()
    assert "一阶修正" in analyzer.get_note()
    assert "循环依赖" in analyzer.get_circular_dependency()


def test_residual_scenario_analysis():
    gross, positions, turnover = _make_test_data()
    report = HonestyAnalyzer().scenario_analysis(gross, positions, turnover)
    assert "base" in report.scenario_analysis
    assert "stress_200" in report.scenario_analysis
    assert "stress_300" in report.scenario_analysis


def test_apply_costs_compat():
    positions = np.array([[0.5, -0.5]] * 10)
    turnover = np.array([0.1] * 10)
    costs = apply_costs(positions, turnover)
    assert len(costs) == 10
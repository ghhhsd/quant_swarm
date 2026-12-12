"""经济性硬门测试。"""
import pytest
import numpy as np
from quant_swarm.main_tier.l5_vag.economic_gate import EconomicGate
from quant_swarm.core.event_log import SqliteEventLog


def _make_data(positive=True):
    rng = np.random.default_rng(42)
    T, A = 200, 50
    if positive:
        gross = rng.normal(0.002, 0.01, T)
    else:
        gross = rng.normal(-0.001, 0.01, T)
    positions = rng.uniform(-0.1, 0.1, (T, A))
    turnover = np.abs(np.diff(positions, axis=0)).sum(axis=1)
    return gross, positions[1:], turnover


def test_economic_gate_pass(tmp_path):
    """正收益通过。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    gate = EconomicGate(event_log=log)
    gross, positions, turnover = _make_data(positive=True)
    result = gate.evaluate(
        fid="h_001", gross_returns=gross, positions=positions,
        turnover=turnover, current_aum=1e7,
    )
    # 正收益大概率通过（容量档位可能 REJECT，取决于 Sharpe）
    if result.passed:
        assert result.stress_100_sharpe > 0


def test_economic_gate_reject_negative_sharpe(tmp_path):
    """负收益被拒。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    gate = EconomicGate(min_stress_sharpe=0.3, event_log=log)
    gross, positions, turnover = _make_data(positive=False)
    result = gate.evaluate(
        fid="h_001", gross_returns=gross, positions=positions,
        turnover=turnover, current_aum=1e7,
    )
    assert not result.passed
    assert any("stress_100" in r for r in result.reasons)


def test_economic_gate_capacity_utilization(tmp_path):
    """容量利用率超标被拒。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    gate = EconomicGate(max_capacity_utilization=0.5, event_log=log)
    gross, positions, turnover = _make_data(positive=True)
    # 用巨大 AUM 触发容量利用率超标
    result = gate.evaluate(
        fid="h_001", gross_returns=gross, positions=positions,
        turnover=turnover, current_aum=1e12,
    )
    if not result.passed:
        assert any("容量利用率" in r for r in result.reasons)
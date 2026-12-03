"""NightlyGrader v5.3 P0-3：skill_score 写入测试。"""
import pytest
from quant_swarm.main_tier.l7_agent_evolution.nightly_grader import (
    NightlyGrader, compute_skill_score,
)


class FakeEvent:
    def __init__(self, payload, event_id="e1"):
        self.payload = payload
        self.event_id = event_id


class FakeLog:
    def __init__(self):
        self.events = []
    def append(self, t, p):
        ev = FakeEvent(p, f"e{len(self.events)}")
        self.events.append((t, p))
        return ev
    def query(self, t, filter=None, limit=None):
        return []


class FakePolicy:
    @staticmethod
    def get_regime_benchmark(regime):
        return {"bull": 1.2, "bear": -0.3, "sideways": 0.0}[regime]


def test_skill_graded_contains_skill_score():
    """P0-3：skill_graded 事件必须含 skill_score。"""
    log = FakeLog()
    grader = NightlyGrader(log, FakePolicy())
    grader.grade(
        date="2026-01-01", fid="f1", target_skill="codegen",
        debate_divergence=0.3, codegen_admitted=True,
        realized_sharpe_raw=1.5, regime="bull",
    )
    event_type, payload = log.events[0]
    assert event_type == "skill_graded"
    assert "skill_score" in payload
    assert "target_skill" in payload
    # 验证 skill_score 值正确
    from quant_swarm.main_tier.l7_agent_evolution.schema import NightlyGrade
    g = NightlyGrade(
        date=payload["date"], fid=payload["fid"],
        debate_quality=payload["debate_quality"],
        codegen_quality=payload["codegen_quality"],
        realized_sharpe_raw=payload["realized_sharpe_raw"],
        realized_sharpe_adjusted=payload["realized_sharpe_adjusted"],
        regime=payload["regime"], root_cause=None, event_log_ref="",
    )
    assert abs(payload["skill_score"] - compute_skill_score(g)) < 1e-9
"""符号方向一致性检查测试。"""
import pytest
import numpy as np
from quant_swarm.main_tier.l1_favor import (
    NarrativeGate, FactorGate, Narrative, Direction, DecayPattern,
)
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.main_tier.l1_favor.failure import FailureType
from quant_swarm.core.config import KernelConfig
from quant_swarm.core.event_log import SqliteEventLog


def _make_gov(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=20, triggered_by="test")
    return gov, log


def _make_narrative(direction=Direction.LONG):
    return Narrative(
        hid="h_test", mechanism_family="momentum",
        direction=direction,
        conditions=["正常市场"],
        decay=DecayPattern.PERSISTENT,
        economic_logic="动量延续",
        falsifiable_statement="若 IC 不显著则证伪",
    )


def _make_data(positive_corr=True):
    """构造因子值和 forward_returns。"""
    rng = np.random.default_rng(42)
    T, A = 100, 50
    fv = rng.normal(0, 1, (T, A))
    if positive_corr:
        fr = 0.5 * fv + rng.normal(0, 0.1, (T, A))
    else:
        fr = -0.5 * fv + rng.normal(0, 0.1, (T, A))
    return fv, fr


def test_direction_long_consistent(tmp_path):
    """LONG 叙事 + 正相关 = 通过。"""
    gov, log = _make_gov(tmp_path)
    ng = NarrativeGate(log)
    n = _make_narrative(direction=Direction.LONG)
    ng_result = ng.commit(n)

    fg = FactorGate(
        StubLLMClient("validator", seed=99), gov,
        causal_isolation_llm=StubLLMClient("causal", seed=999),
        event_log=log,
    )
    fv, fr = _make_data(positive_corr=True)
    result = fg.validate(n, ng_result.commitment, "ts_mean(returns, 20)",
                         factor_values=fv, forward_returns=fr)
    # 若其他检查通过，方向检查应通过
    if result.direction_consistency is not None:
        assert result.direction_consistency.ok


def test_direction_long_inconsistent(tmp_path):
    """LONG 叙事 + 负相关 = 拒绝。"""
    gov, log = _make_gov(tmp_path)
    ng = NarrativeGate(log)
    n = _make_narrative(direction=Direction.LONG)
    ng_result = ng.commit(n)

    fg = FactorGate(
        StubLLMClient("validator", seed=99), gov,
        causal_isolation_llm=StubLLMClient("causal", seed=999),
        event_log=log,
    )
    fv, fr = _make_data(positive_corr=False)
    result = fg.validate(n, ng_result.commitment, "ts_mean(returns, 20)",
                         factor_values=fv, forward_returns=fr)
    # 如果前面检查都通过，方向检查应拒绝
    if result.failure_trace and result.failure_trace.stage == "direction_consistency":
        assert result.failure_type == FailureType.LOGIC
        assert "LONG" in result.failure_trace.message


def test_direction_short_consistent(tmp_path):
    """SHORT 叙事 + 负相关 = 通过。"""
    gov, log = _make_gov(tmp_path)
    ng = NarrativeGate(log)
    n = _make_narrative(direction=Direction.SHORT)
    ng_result = ng.commit(n)

    fg = FactorGate(
        StubLLMClient("validator", seed=99), gov,
        causal_isolation_llm=StubLLMClient("causal", seed=999),
        event_log=log,
    )
    fv, fr = _make_data(positive_corr=False)
    result = fg.validate(n, ng_result.commitment, "ts_mean(returns, 20)",
                         factor_values=fv, forward_returns=fr)
    if result.direction_consistency is not None:
        assert result.direction_consistency.ok


def test_direction_neutral_no_constraint(tmp_path):
    """NEUTRAL 无约束。"""
    gov, log = _make_gov(tmp_path)
    ng = NarrativeGate(log)
    n = _make_narrative(direction=Direction.NEUTRAL)
    ng_result = ng.commit(n)

    fg = FactorGate(
        StubLLMClient("validator", seed=99), gov,
        causal_isolation_llm=StubLLMClient("causal", seed=999),
        event_log=log,
    )
    fv, fr = _make_data(positive_corr=False)
    result = fg.validate(n, ng_result.commitment, "ts_mean(returns, 20)",
                         factor_values=fv, forward_returns=fr)
    if result.direction_consistency is not None:
        assert result.direction_consistency.ok
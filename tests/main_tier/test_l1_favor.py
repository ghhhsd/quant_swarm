"""
L1 FaVOR 测试。

1. 叙事回测前锁定，二次 commit 被拒
2. 非 LLM 事实校验三类约束
3. 异构 LLM 校验与 facts 组合判定
4. 五类 Failure Trace 差异化分流
5. 门控拒绝不重试
6. 叙事-结果一致性
7. 事实校验失败短路
"""
import pytest
import numpy as np

from main_tier.l1_favor import (
    FavorLayer, Narrative, Direction, DecayPattern,
    NarrativeCommitter, FailureType, NarrativeConsistencyChecker,
)
from main_tier.l1_favor.facts import FactChecker
from main_tier.l2_agents.llm_client import StubLLMClient
from main_tier.l0_governance import GovernanceLayer
from core.config import KernelConfig
from core.event_log import EventLog


def _make_favor(tmp_path):
    log = EventLog(str(tmp_path / "events.jsonl"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=20, triggered_by="test")
    return FavorLayer(
        validator_llm=StubLLMClient("validator", seed=99),
        governance=gov,
        codegen_llm=StubLLMClient("codegen", seed=1),
        event_log=log,
    )


def _make_narrative(hid="h_test", family="momentum",
                    direction=Direction.LONG,
                    decay=DecayPattern.PERSISTENT):
    return Narrative(
        hid=hid, mechanism_family=family,
        direction=direction,
        conditions=["高流动性市场", "非极端波动"],
        decay=decay,
        economic_logic="动量延续效应：过去赢家继续跑赢",
        falsifiable_statement="若 OOS 期 IC 不显著为正，则假设被证伪",
    )


def test_narrative_commit_once(tmp_path):
    log = EventLog(str(tmp_path / "events.jsonl"))
    committer = NarrativeCommitter(log)
    n = _make_narrative()
    c1 = committer.commit(n)
    assert c1.hash
    with pytest.raises(ValueError):
        committer.commit(n)


def test_fact_check_data_observability():
    fc = FactChecker()
    n = _make_narrative()
    r = fc.check_data_observability(n, "unknown_field * 2")
    assert not r.ok
    r = fc.check_data_observability(n, "ts_mean(returns, 20)")
    assert r.ok
    r = fc.check_data_observability(n, "ts_mean(returns, 1000)")
    assert not r.ok


def test_fact_check_economic_prior():
    fc = FactChecker()
    n = _make_narrative(family="momentum", direction=Direction.SHORT)
    assert not fc.check_economic_prior(n).ok
    n = _make_narrative(family="momentum", direction=Direction.LONG)
    assert fc.check_economic_prior(n).ok


def test_fact_check_mechanism_alignment():
    fc = FactChecker()
    n = _make_narrative(family="liquidity")
    r = fc.check_mechanism_alignment(n, "ts_mean(returns, 20)")
    assert not r.ok
    r = fc.check_mechanism_alignment(n, "ts_mean(turnover, 20)")
    assert r.ok


def test_fact_fail_short_circuits(tmp_path):
    favor = _make_favor(tmp_path)
    n = _make_narrative(family="liquidity")
    result = favor.validate(n, "ts_mean(returns, 20)")
    assert not result.passed
    assert result.failure_type == FailureType.LOGIC
    assert result.failure_trace.stage == "fact_check"
    assert result.validator_verdict is None


def test_direction_inconsistency():
    checker = NarrativeConsistencyChecker()
    n = _make_narrative(direction=Direction.LONG)
    ic_series = np.array([0.05, 0.04, 0.03, 0.02])
    r = checker.check_all(n, factor_returns_corr=-0.02, ic_series=ic_series)
    assert not r.consistent
    assert not r.direction_match
    r = checker.check_all(n, factor_returns_corr=0.03, ic_series=ic_series)
    assert r.consistent


def test_decay_persistent_vs_fast():
    checker = NarrativeConsistencyChecker()
    n = _make_narrative(decay=DecayPattern.PERSISTENT)
    ic_persistent = np.array([0.05, 0.045, 0.04, 0.038])
    assert checker.check_decay(n, ic_persistent)
    ic_fast = np.array([0.05, 0.02, 0.005, 0.001])
    assert not checker.check_decay(n, ic_fast)


def test_heal_strategy_routing():
    from main_tier.l1_favor.failure import HEAL_STRATEGY, RETRYABLE
    assert HEAL_STRATEGY[FailureType.SYNTAX] == "retry_codegen"
    assert HEAL_STRATEGY[FailureType.GATE_REJECTED] == "record_negative"
    assert not RETRYABLE[FailureType.GATE_REJECTED]
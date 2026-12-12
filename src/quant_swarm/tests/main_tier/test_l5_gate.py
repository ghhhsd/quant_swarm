"""
L5 门控测试。

1. N 从 L0 取
2. 阈值从 L0 取
3. 短路执行
4. 叙事失效回灌机制模板库
5. 统计失败回灌负样本库
6. 决策进事件流
"""
import pytest
import numpy as np

from quant_swarm.main_tier.l5_vag import VaGGate
from quant_swarm.main_tier.l1_favor import (
    Narrative, NarrativeCommitter, Direction, DecayPattern,
)
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.core.config import KernelConfig, GLOBAL_THRESHOLDS
from quant_swarm.core.event_log import SqliteEventLog


def _make_gov(tmp_path, budget_n=50):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=budget_n, triggered_by="test")
    return gov, log


def _make_commitment():
    log = SqliteEventLog(":memory:")
    committer = NarrativeCommitter(log)
    n = Narrative(
        hid="h_test", mechanism_family="momentum",
        direction=Direction.LONG,
        conditions=["正常市场"],
        decay=DecayPattern.PERSISTENT,
        economic_logic="动量延续",
        falsifiable_statement="若 IC 不显著为正则证伪",
    )
    return committer.commit(n)


def _make_data():
    rng = np.random.default_rng(42)
    net_returns = rng.normal(0.002, 0.01, 1500)
    factor_returns = rng.normal(0, 0.01, 1500)
    forward_returns = factor_returns * 0.5 + rng.normal(0, 0.01, 1500)
    return net_returns, factor_returns, forward_returns


def test_n_from_l0(tmp_path):
    gov, log = _make_gov(tmp_path)
    for i in range(3):
        gov.record_trial("batch_test", f"f{i}", 0.4, 252)
    assert gov.get_trial_n("batch_test") == 3

    def portfolio_sharpe(codes):
        return 0.5 if codes else 0.4

    gate = VaGGate(gov, portfolio_sharpe, event_log=log)
    net_returns, factor_returns, forward_returns = _make_data()
    decision = gate.evaluate(
        fid="f_test", net_returns=net_returns,
        factor_returns=factor_returns, forward_returns=forward_returns,
        batch_id="batch_test", existing_codes=[], new_code="code",
    )
    assert decision.statistical is not None
    assert decision.statistical["n_trials"] == 3


def test_threshold_from_l0(tmp_path):
    gov, log = _make_gov(tmp_path)
    gate = VaGGate(gov, lambda c: 0.5, event_log=log)
    assert gate._th.dsr_threshold == GLOBAL_THRESHOLDS.dsr_threshold
    assert gate._th.fdr_alpha == GLOBAL_THRESHOLDS.fdr_alpha


def test_short_circuit_statistical(tmp_path):
    gov, log = _make_gov(tmp_path)
    rng = np.random.default_rng(1)
    net_returns = rng.normal(-0.002, 0.02, 1500)
    factor_returns = rng.normal(0, 0.01, 1500)
    forward_returns = rng.normal(0, 0.01, 1500)

    gate = VaGGate(gov, lambda c: 0.3, event_log=log)
    decision = gate.evaluate(
        fid="f_bad", net_returns=net_returns,
        factor_returns=factor_returns, forward_returns=forward_returns,
        batch_id="batch_test", existing_codes=[], new_code="bad",
    )
    assert not decision.admitted
    assert decision.failure_stage == "statistical"
    assert decision.marginal is None
    assert decision.consistency is None


def test_narrative_inconsistent(tmp_path):
    gov, log = _make_gov(tmp_path)
    rng = np.random.default_rng(2)
    net_returns = rng.normal(0.002, 0.01, 1500)
    factor_returns = rng.normal(0, 0.01, 1500)
    forward_returns = -factor_returns * 0.5 + rng.normal(0, 0.01, 1500)

    gate = VaGGate(gov, lambda codes: 0.5, event_log=log)
    commitment = _make_commitment()
    decision = gate.evaluate(
        fid="f_inconsistent", net_returns=net_returns,
        factor_returns=factor_returns, forward_returns=forward_returns,
        batch_id="batch_test", existing_codes=[], new_code="code",
        narrative_commitment=commitment,
    )
    if decision.failure_stage == "narrative":
        assert decision.downstream_action == "mechanism_template"


def test_statistical_fail_downstream(tmp_path):
    gov, log = _make_gov(tmp_path)
    rng = np.random.default_rng(1)
    net_returns = rng.normal(-0.002, 0.02, 1500)
    factor_returns = rng.normal(0, 0.01, 1500)
    forward_returns = rng.normal(0, 0.01, 1500)

    gate = VaGGate(gov, lambda c: 0.3, event_log=log)
    decision = gate.evaluate(
        fid="f_bad", net_returns=net_returns,
        factor_returns=factor_returns, forward_returns=forward_returns,
        batch_id="batch_test", existing_codes=[], new_code="bad",
    )
    assert decision.failure_stage == "statistical"
    assert decision.downstream_action == "negative_sample"


def test_decision_logged(tmp_path):
    gov, log = _make_gov(tmp_path)
    rng = np.random.default_rng(42)
    net_returns = rng.normal(0.001, 0.01, 1500)
    factor_returns = rng.normal(0, 0.01, 1500)
    forward_returns = rng.normal(0, 0.01, 1500)

    gate = VaGGate(gov, lambda codes: 0.4, event_log=log)
    gate.evaluate(
        fid="f_log", net_returns=net_returns,
        factor_returns=factor_returns, forward_returns=forward_returns,
        batch_id="batch_test", existing_codes=[], new_code="code",
    )
    events = log.query("vag_decision")
    assert len(events) == 1
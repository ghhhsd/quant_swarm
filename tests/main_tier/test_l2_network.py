"""
L2 多 Agent 网络测试。

1. 全流程跑通
2. 结构化输出
3. Token 治理消耗
4. 异构警告
5. 叙事预承诺硬约束
6. 辩论轮数预算
7. 收敛判据
"""
import pytest

from main_tier.l2_agents import (
    MultiAgentNetwork, StubLLMClient, AgentFailure,
)
from main_tier.l0_governance import GovernanceLayer
from main_tier.l1_favor import (
    FavorLayer, Narrative, Direction, DecayPattern,
)
from core.config import KernelConfig
from core.event_log import EventLog


def _make_network(tmp_path):
    log = EventLog(str(tmp_path / "events.jsonl"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=20, triggered_by="test")
    return MultiAgentNetwork(
        governance=gov,
        analyst_llm=StubLLMClient("analyst", seed=1),
        debate_llm=StubLLMClient("debate", seed=2),
        codegen_llm=StubLLMClient("codegen", seed=3),
        max_debate_rounds=3,
        convergence_threshold=0.15,
    ), gov, log


def _make_favor_result(gov, log):
    favor = FavorLayer(
        validator_llm=StubLLMClient("validator", seed=99),
        governance=gov,
        codegen_llm=StubLLMClient("codegen", seed=1),
        event_log=log,
    )
    hyp = Narrative(
        hid="h_test", mechanism_family="momentum",
        direction=Direction.LONG,
        conditions=["正常市场"],
        decay=DecayPattern.PERSISTENT,
        economic_logic="动量延续",
        falsifiable_statement="若 OOS 不显著则证伪",
    )
    return favor.validate(hyp, "ts_mean(returns, 20) - ts_mean(returns, 60)")


def test_full_flow(tmp_path):
    net, gov, log = _make_network(tmp_path)
    fr = _make_favor_result(gov, log)
    if not fr.passed:
        pytest.skip("Stub 输出未通过 L1，跳过")
    result = net.run(fr)
    assert len(result.analysts) == 2
    assert result.debate.n_rounds >= 1
    assert result.codegen.hid == "h_test"
    assert result.codegen.expression
    assert len(result.all_llm_hashes) > 0


def test_governance_consumed(tmp_path):
    net, gov, log = _make_network(tmp_path)
    fr = _make_favor_result(gov, log)
    if not fr.passed:
        pytest.skip("Stub 输出未通过 L1")
    initial_token = gov.quota.current.token_remaining
    net.run(fr)
    assert gov.quota.current.token_remaining < initial_token


def test_reject_without_narrative(tmp_path):
    net, gov, log = _make_network(tmp_path)
    from main_tier.l1_favor.favor import FavorResult
    hyp = Narrative(
        hid="h_bad", mechanism_family="momentum",
        direction=Direction.LONG,
        conditions=[], decay=DecayPattern.PERSISTENT,
        economic_logic="test", falsifiable_statement="test",
    )
    fr = FavorResult(passed=True, hid="h_bad", narrative=hyp,
                     narrative_commitment=None, code="ts_mean(returns, 10)")
    with pytest.raises(AgentFailure):
        net.run(fr)


def test_heterogeneous_warning(tmp_path, capsys):
    log = EventLog(str(tmp_path / "events.jsonl"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=20)
    same_client = StubLLMClient("same", seed=1)
    net = MultiAgentNetwork(
        governance=gov,
        analyst_llm=same_client,
        debate_llm=StubLLMClient("debate"),
        codegen_llm=same_client,
    )
    captured = capsys.readouterr()
    assert "同源" in captured.out or "WARN" in captured.out


def test_debate_convergence(tmp_path):
    net, gov, log = _make_network(tmp_path)
    fr = _make_favor_result(gov, log)
    if not fr.passed:
        pytest.skip("Stub 输出未通过 L1")
    result = net.run(fr)
    assert result.debate.final_divergence >= 0
    assert result.debate.n_rounds <= 3
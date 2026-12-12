"""
L2 多 Agent 网络测试（拆门后）。

接口变更：
- 旧：`network.run(favor_result)`
- 新：`network.run(narrative, commitment)`

测试流程：
1. 用 NarrativeGate 产出 narrative + commitment
2. 用 network.run(narrative, commitment)
"""
import pytest

from quant_swarm.main_tier.l2_agents import (
    MultiAgentNetwork, StubLLMClient, AgentFailure,
)
from quant_swarm.main_tier.l1_favor import (
    NarrativeGate, Narrative, Direction, DecayPattern,
)
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.core.config import KernelConfig
from quant_swarm.core.event_log import SqliteEventLog


def _make_network(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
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


def _make_narrative(hid="h_test"):
    return Narrative(
        hid=hid, mechanism_family="momentum",
        direction=Direction.LONG,
        conditions=["正常市场"],
        decay=DecayPattern.PERSISTENT,
        economic_logic="动量延续",
        falsifiable_statement="若 OOS 不显著则证伪",
    )


def _make_narrative_gate_result(log, narrative):
    gate = NarrativeGate(log)
    return gate.commit(narrative)


def test_full_flow(tmp_path):
    """全流程跑通。"""
    net, gov, log = _make_network(tmp_path)
    narrative = _make_narrative()
    ng_result = _make_narrative_gate_result(log, narrative)

    result = net.run(narrative, ng_result.commitment)
    assert len(result.analysts) == 2
    assert result.debate.n_rounds >= 1
    assert result.codegen.hid == "h_test"
    assert result.codegen.expression
    assert len(result.all_llm_hashes) > 0


def test_governance_consumed(tmp_path):
    """Token 治理消耗。"""
    net, gov, log = _make_network(tmp_path)
    narrative = _make_narrative()
    ng_result = _make_narrative_gate_result(log, narrative)

    initial_token = gov.quota.current.token_remaining
    net.run(narrative, ng_result.commitment)
    assert gov.quota.current.token_remaining < initial_token


def test_reject_without_narrative_commitment(tmp_path):
    """无 commitment 被拒。"""
    net, gov, log = _make_network(tmp_path)
    narrative = _make_narrative()
    with pytest.raises(AgentFailure) as exc_info:
        net.run(narrative, None)
    assert "未预承诺" in exc_info.value.message


def test_reject_hid_mismatch(tmp_path):
    """hid 不一致被拒。"""
    net, gov, log = _make_network(tmp_path)
    n1 = _make_narrative(hid="h1")
    n2 = _make_narrative(hid="h2")
    ng_result = _make_narrative_gate_result(log, n1)

    with pytest.raises(AgentFailure) as exc_info:
        net.run(n2, ng_result.commitment)
    assert "commitment.hid" in exc_info.value.message


def test_heterogeneous_warning(tmp_path, capsys):
    """异构警告。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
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
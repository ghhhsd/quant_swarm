"""L2 接入 AuditedLLMClient 测试（v5.5）。

覆盖：
1. BaseAgent 统一走 AuditedLLMClient.complete_sync（无旧回退路径）
2. 事件流记录 llm_call_initiated / llm_call_completed
3. agent_trace 含 llm_snapshot_ref / llm_fingerprint
4. prompt_hash 与 output_hash 不同（旧版相同，溯源失效）
"""
import pytest

from quant_swarm.core.config import KernelConfig, AGENT_CAPABILITIES
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.llm import create_llm_client, SnapshotStore
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.main_tier.l2_agents.base_agent import BaseAgent
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient


class _ConcreteAgent(BaseAgent):
    role = "test_agent"

    def run(self, prompt: str):
        return self._call_llm(prompt)


@pytest.fixture(autouse=True)
def _grant_capability():
    """确保测试角色有 llm_call 能力（能力矩阵是硬约束）。"""
    AGENT_CAPABILITIES.setdefault("test_agent", set()).add("llm_call")
    yield
    AGENT_CAPABILITIES["test_agent"].discard("llm_call")


def _make_agent(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=10, triggered_by="test")
    stub = StubLLMClient("stub", seed=1)
    audited = create_llm_client(
        event_log=log, stub_backend=stub,
        snapshot_store=SnapshotStore(str(tmp_path / "snapshots")),
    )
    agent = _ConcreteAgent(audited, gov, model_hint="stub")
    return agent, log


def test_l2_uses_audited_client(tmp_path):
    agent, log = _make_agent(tmp_path)
    record = agent.run("test prompt")
    assert record.output
    assert len(log.query("llm_call_initiated")) >= 1
    assert len(log.query("llm_call_completed")) >= 1


def test_agent_trace_has_snapshot_ref(tmp_path):
    agent, log = _make_agent(tmp_path)
    agent.run("test prompt")
    traces = log.query("agent_trace")
    assert len(traces) >= 1
    payload = traces[-1].payload
    assert "llm_snapshot_ref" in payload
    assert "llm_fingerprint" in payload


def test_prompt_and_output_hash_differ(tmp_path):
    agent, log = _make_agent(tmp_path)
    agent.run("test prompt")
    trace = log.query("agent_trace")[-1].payload
    assert trace["prompt_hash"] != trace["output_hash"]

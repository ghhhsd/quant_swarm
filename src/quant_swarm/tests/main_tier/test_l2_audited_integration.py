"""L2 接入 AuditedLLMClient 测试（v5.2）。

覆盖：
1. 注入 AuditedLLMClient 后，L2 Agent 的 _call_llm 走审计路径
2. 事件流记录 llm_call_initiated / llm_call_completed
3. 快照引用写入 agent_trace
"""
import pytest

from core.config import KernelConfig
from core.event_log import EventLog
from core.llm import AuditedLLMClient, SnapshotStore, Throttler
from main_tier.l0_governance import GovernanceLayer
from main_tier.l2_agents.base_agent import BaseAgent
from main_tier.l2_agents.llm_client import StubLLMClient


class _ConcreteAgent(BaseAgent):
    """测试用具体 Agent。"""
    role = "test_agent"
    def run(self, prompt: str):
        return self._call_llm(prompt)


def _make_agent(tmp_path):
    log = EventLog(str(tmp_path / "events.jsonl"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=10, triggered_by="test")
    stub_llm = StubLLMClient("stub", seed=1)
    audited = AuditedLLMClient(
        stub_llm, event_log=log,
        snapshot_store=SnapshotStore(str(tmp_path / "snapshots")),
        throttler=Throttler(rate=100.0, capacity=10),
    )
    agent = _ConcreteAgent(stub_llm, gov, audited_client=audited)
    return agent, log


def test_l2_uses_audited_client(tmp_path):
    """L2 Agent 走审计路径。"""
    agent, log = _make_agent(tmp_path)
    record = agent.run("test prompt")
    assert record.output
    # 事件流应有审计事件
    assert len(log.query("llm_call_initiated")) >= 1
    assert len(log.query("llm_call_completed")) >= 1


def test_agent_trace_has_snapshot_ref(tmp_path):
    """agent_trace 含快照引用。"""
    agent, log = _make_agent(tmp_path)
    agent.run("test prompt")
    traces = log.query("agent_trace")
    assert len(traces) >= 1
    # 审计路径下 agent_trace 应含 llm_snapshot_ref
    assert "llm_snapshot_ref" in traces[-1].payload
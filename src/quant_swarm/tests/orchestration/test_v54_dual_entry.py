"""v5.4 批次 6-10：双入口编排端到端验收。"""
import numpy as np

from quant_swarm.core.backtest import PanelData
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.llm import create_llm_client
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient
from quant_swarm.orchestration.orchestrator import Orchestrator


def _panel(T=200, A=8, seed=7):
    rng = np.random.default_rng(seed)
    fields = {
        k: rng.normal(0, 0.01, (T, A))
        for k in ("returns", "close", "volume", "turnover",
                  "pe_ratio", "market_cap")
    }
    return PanelData(
        fields=fields, dates=[str(i) for i in range(T)],
        assets=[f"a{i}" for i in range(A)], contract_hash="v54-test",
    )


class _PromptGateStub:
    def __init__(self, event_log):
        self.event_log = event_log

    def finalize_due(self):
        self.event_log.append("finalize_due_called", {})
        return []


def test_v54_events_and_user_provenance_reach_trial_ledger(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    llm = create_llm_client(
        event_log=log, stub_backend=StubLLMClient("stub", seed=3),
        snapshot_store=None,
    )
    prompt_gate = _PromptGateStub(log)
    orchestrator = Orchestrator(
        event_log=log, llm=llm, panel=_panel(), prompt_gate=prompt_gate)

    result = orchestrator.run(
        1, total_budget=4,
        user_narratives=[{
            "text": "用户叙事：均线突破后成交量放大，动量效应可能延续",
            "author": "analyst", "family": "momentum", "ts": 100.0,
        }],
    )

    types = [e.event_type for e in log.events]
    for required in (
        "policy_inputs_snapshot", "budget_allocated",
        "narrative_intake_accepted", "backtested", "gate_decision",
        "finalize_due_called",
    ):
        assert required in types, f"缺少 v5.4 事件 {required}"

    accepted = [e for e in log.events
                if e.event_type == "narrative_intake_accepted"]
    user_records = [e for e in accepted
                    if e.payload["provenance"]["source"] == "user_directed"]
    assert len(user_records) == 1

    trial_events = [e for e in log.events
                    if e.event_type == "trial_recorded"
                    and e.payload["provenance"].get("source") == "user_directed"]
    assert trial_events
    assert all(e.payload["mode"] == "production" for e in trial_events)

    assert result["budget_allocation"].total_budget >= 4
    assert result["policy_inputs_snapshot"].content_hash()
    assert "drift_report" in result
    assert result["l7_tick"] is None

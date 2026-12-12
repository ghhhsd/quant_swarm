"""冷启动因子挖掘端到端冒烟测试（v5.6）。

验收目标：用 StubLLM + 内存 Panel 跑完 L0–L7 全链路，断言：
1. 阶段事件按序出现，N > 0 且进入统计门
2. 统计门拒绝无效因子（零值因子不应转正）
3. 注入放行门控时，转正因子进入 FactorMemory（成为下一轮去重参照）
4. Narrator 冷启动降级留痕（dedup_skipped / cold_start）
"""
import numpy as np
import pytest

from quant_swarm.core.backtest import PanelData
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.llm import create_llm_client
from quant_swarm.core.memory.factor_memory import FactorMemory
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient
from quant_swarm.main_tier.l5_vag.result import GateDecision
from quant_swarm.orchestration.orchestrator import Orchestrator


FLOW_STAGES = (
    "direction_selected", "narrative_proposed", "proxy_screened",
    "l2_encoded", "backtested", "gate_decision", "ablation_done",
)


def _panel(seed=7, T=200, A=8):
    rng = np.random.default_rng(seed)
    fields = {
        k: rng.normal(0, 0.01, (T, A))
        for k in ("returns", "close", "volume", "turnover",
                  "pe_ratio", "market_cap")
    }
    return PanelData(
        fields=fields, dates=[str(i) for i in range(T)],
        assets=[f"a{i}" for i in range(A)], contract_hash="e2e-test",
    )


class _AllowAllGate:
    """测试专用：放行所有因子，用于验证 shadow → promotion 分支。"""

    def evaluate(self, **kwargs):
        return GateDecision(admitted=True, fid=kwargs["fid"])


def _orchestrator(tmp_path, panel, gate=None, factor_memory=None):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    llm = create_llm_client(
        event_log=log,
        stub_backend=StubLLMClient("stub", seed=1),
        snapshot_store=None,
    )
    o = Orchestrator(
        event_log=log, llm=llm, panel=panel,
        gate=gate, factor_memory=factor_memory,
    )
    return o, log


def test_cold_start_full_pipeline(tmp_path):
    """阶段事件按序出现，N 真实进入统计门。"""
    o, log = _orchestrator(tmp_path, _panel())
    result = o.run(1, total_budget=2)

    # 流程事件全部出现
    types = [e.event_type for e in log.events]
    for stage in FLOW_STAGES:
        assert stage in types, f"缺少阶段事件 {stage}"

    # N 口径：叙事提出不计 N，代理筛/编码/回测计入
    n = result["gov"].get_trial_n(result["batch_id"])
    assert n >= 6, f"N 应至少覆盖代理筛+编码+回测，实际 {n}"

    # 统计门真的拿到 N
    decisions = [
        i["gate_decision"] for i in result["backtested"]
        if i.get("gate_decision") is not None
    ]
    assert decisions
    assert all(d.statistical["n_trials"] == n for d in decisions)

    # 零值因子被拒绝（正确的统计行为）
    assert all(not d.admitted for d in decisions)

    # 冷启动降级留痕
    cold = [e for e in log.events if e.event_type == "direction_selected"]
    assert cold[0].payload["cold_start"] is True
    screened = [e for e in log.events if e.event_type == "proxy_screened"]
    assert all(e.payload["dedup_skipped"] for e in screened)


def test_promotion_updates_factor_memory(tmp_path):
    """转正因子进因子池，成为下一轮去重参照。"""
    panel = _panel()
    fm = FactorMemory(event_log=SqliteEventLog(str(tmp_path / "fm.jsonl")))
    # 用同一个 log 保证投影与编排同源
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    llm = create_llm_client(
        event_log=log,
        stub_backend=StubLLMClient("stub", seed=1),
        snapshot_store=None,
    )
    fm = FactorMemory(event_log=log)
    o = Orchestrator(event_log=log, llm=llm, panel=panel,
                     gate=_AllowAllGate(), factor_memory=fm)

    result = o.run(1, total_budget=2, manual_review_passed=True)

    assert len(result["promoted"]) > 0
    assert fm.size() == len(result["promoted"])
    promoted_events = [e for e in log.events if e.event_type == "promoted"]
    assert len(promoted_events) == len(result["promoted"])
    assert all("lineage" in e.payload for e in promoted_events)

    # 阶段 7/8 真实落地：消融变体 + shadow 开/闭事件 + 血统投影
    ablations = [e for e in log.events if e.event_type == "ablation_done"]
    assert any(e.payload.get("result", {}).get("variants")
               for e in ablations)
    shadow_started = [e for e in log.events if e.event_type == "shadow_started"]
    shadow_ended = [e for e in log.events if e.event_type == "shadow_ended"]
    assert shadow_started and shadow_ended
    assert all(e.payload.get("threshold") is not None
               for e in shadow_started + shadow_ended)
    assert result["lineage_graph"].size() >= len(result["promoted"])
    expressions = fm.get_active_expressions()
    assert expressions and all(expr for expr in expressions)


def test_narrator_generates_falsifiable_narratives(tmp_path):
    """Narrator 产出可证伪叙事并写 narrative_proposed。"""
    o, log = _orchestrator(tmp_path, _panel())
    result = o.run(1, total_budget=2)

    narratives = result["narratives"]
    assert narratives
    for n in narratives:
        assert n.economic_logic.strip()
        assert n.falsifiable_statement.strip()
        assert n.mechanism_family

    proposed = [e for e in log.events if e.event_type == "narrative_proposed"]
    assert len(proposed) == len(narratives)
    assert all(e.payload.get("narrative_hash") for e in proposed)

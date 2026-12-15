"""v5.9 协作可审计性五条可失败断言（含负向对照）。

G1 Saga 三态与通行记录 / G2 事件流写序列化点 / G3 补偿不冲销 N /
G4 裁判三票串行短路 / G5 agent-hop trace 只挂 event_ref。
"""
import sqlite3

import numpy as np
import pytest

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.events import (
    AGENT_HOP_COMPLETED, AGENT_HOP_STARTED,
    REFEREE_SHORT_CIRCUIT, REFEREE_VOTE_CAST,
    SAGA_EDGE_SKIPPED, SAGA_EDGE_TRAVERSED,
    SAGA_STEP_COMPENSATED, SAGA_STEP_COMPLETED,
    SAGA_STEP_SKIPPED, SAGA_STEP_STARTED,
    SAGA_COMPENSATION_N_PRESERVED,
)
from quant_swarm.core.invariant.referee_panel import (
    InvariantRefereePanel, REFEREE_ORDER,
)
from quant_swarm.core.llm import create_llm_client
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient
from quant_swarm.orchestration.orchestrator import (
    DegradationPolicy, Orchestrator, SagaExecutor, _SkipStep,
)


def _log(tmp_path, name="events.jsonl"):
    return SqliteEventLog(str(tmp_path / name))


def _panel(seed=11, T=60, A=4):
    from quant_swarm.core.backtest import PanelData
    rng = np.random.default_rng(seed)
    fields = {k: rng.normal(0, 0.01, (T, A)) for k in (
        "returns", "close", "volume", "turnover", "pe_ratio", "market_cap")}
    return PanelData(fields=fields, dates=[str(i) for i in range(T)],
                     assets=[f"a{i}" for i in range(A)],
                     contract_hash="v59-test")


def _pipeline(tmp_path):
    log = _log(tmp_path)
    llm = create_llm_client(event_log=log,
                            stub_backend=StubLLMClient("stub", seed=1),
                            snapshot_store=None)
    return Orchestrator(event_log=log, llm=llm, panel=_panel()), log


# ----------------------------------------------------------------------
# G1：Saga 三态
# ----------------------------------------------------------------------
def test_saga_writes_started_and_skipped_with_reason(tmp_path):
    log = _log(tmp_path)
    saga = SagaExecutor(log)

    def _skip(ctx):
        raise _SkipStep("无叙事可供编码", edge="screen_to_l2", hid="h1")

    saga.add_step("l2_agent_coding", _skip)
    saga.execute({"batch_id": "b1"})

    started = [e for e in log.events if e.event_type == SAGA_STEP_STARTED]
    skipped = [e for e in log.events if e.event_type == SAGA_STEP_SKIPPED]
    assert len(started) == 1
    assert skipped[0].payload == {
        "step": "l2_agent_coding",
        "skip_reason": "无叙事可供编码",
        "skip_kind": "precondition_unmet",
        "edge": "screen_to_l2",
        "hid": "h1",
        "input_fingerprint": started[0].payload["input_fingerprint"],
    }


def test_saga_writes_completed_and_compensated(tmp_path):
    """负向对照：失败触发补偿，补偿事件明确不冲销 N。"""
    log = _log(tmp_path)
    saga = SagaExecutor(log)

    def _ok(ctx):
        ctx["done"] = True
        return ctx

    def _boom(ctx):
        raise RuntimeError("downstream failed")

    saga.add_step("first", _ok, compensation=lambda ctx: None)
    saga.add_step("second", _boom)
    with pytest.raises(RuntimeError):
        saga.execute({"batch_id": "b1"})

    events = [e.event_type for e in log.events]
    assert SAGA_STEP_COMPLETED in events
    assert SAGA_STEP_COMPENSATED in events
    comp = [e for e in log.events if e.event_type == SAGA_STEP_COMPENSATED][0]
    assert comp.payload["n_immutable"] is True


def test_pipeline_records_edges_and_skip_reasons(tmp_path):
    class _AllowAllGate:
        def evaluate(self, **kwargs):
            from quant_swarm.main_tier.l5_vag.result import GateDecision
            return GateDecision(admitted=True, fid=kwargs["fid"])

    orch, log = _pipeline(tmp_path)
    orch.gate = _AllowAllGate()   # 让候选走过消融与 shadow 边
    orch.run(1, total_budget=2, batch_id="edge-batch")

    traversed = [e for e in log.events
                 if e.event_type == SAGA_EDGE_TRAVERSED]
    assert traversed
    assert {e.payload["edge"] for e in traversed} >= {
        "screen_to_l2", "gate_to_ablation", "ablation_to_shadow"}
    # 被跳过的边必须带 skip_reason（审计"非漏执行"）
    for e in log.events:
        if e.event_type == SAGA_EDGE_SKIPPED:
            assert e.payload["skip_reason"]


# ----------------------------------------------------------------------
# G2：事件流写序列化点
# ----------------------------------------------------------------------
def test_two_log_instances_keep_one_hash_chain(tmp_path):
    path = str(tmp_path / "shared.jsonl")
    a = SqliteEventLog(path)
    b = SqliteEventLog(path)      # 构造时文件为空，内存链尾仍是 GENESIS

    a.append("e1", {"i": 1})
    b.append("e2", {"i": 2})
    a.append("e3", {"i": 3})

    chain = SqliteEventLog(path).verify_chain_from_file()
    assert chain == [], f"多实例共写断链: {chain}"
    events = SqliteEventLog(path).get_events()
    assert events[1].prev_hash == events[0].content_hash
    assert events[2].prev_hash == events[1].content_hash


def test_tampered_chain_is_detected(tmp_path):
    """负向对照：prev_hash 被改写必须被链校验抓到。"""
    path = tmp_path / "tampered.db"
    log = SqliteEventLog(str(path))
    log.append("e0", {})
    log.append("e1", {})

    # 越权直写：触发器挡 UPDATE，哈希链兜底篡改
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TRIGGER events_no_update")
    conn.execute("UPDATE events SET prev_hash='WRONG' WHERE id=2")
    conn.commit()
    conn.close()

    assert SqliteEventLog(str(path)).verify_chain_from_file()


# ----------------------------------------------------------------------
# G3：补偿不冲销 N
# ----------------------------------------------------------------------
def test_compensation_never_shrinks_n(tmp_path, monkeypatch):
    orch, log = _pipeline(tmp_path)

    def _boom(ctx):
        raise RuntimeError("forced failure for compensation")

    monkeypatch.setattr(orch, "_l6_shadow", _boom)
    with pytest.raises(RuntimeError):
        orch.run(1, total_budget=2, batch_id="n-batch")

    preserved = [e for e in log.events
                 if e.event_type == SAGA_COMPENSATION_N_PRESERVED]
    assert preserved, "没有补偿不冲销 N 的断言留痕"
    assert all(e.payload["n_before"] == e.payload["n_after"]
               for e in preserved)
    # 被补偿撤回的候选，其历史计数事件仍保留
    assert any(e.event_type in ("backtested", "gate_decision")
               for e in log.events)
    assert not [e for e in log.events
                if e.event_type == "saga_compensation_n_violation"]


# ----------------------------------------------------------------------
# G4：裁判三票串行短路
# ----------------------------------------------------------------------
def test_referee_panel_short_circuits_with_honest_skips(tmp_path):
    log = _log(tmp_path)

    def _validator(role, item, ctx):
        return False, "契约校验失败"

    def _must_not_run(role, item, ctx):
        pytest.fail(f"短路后不应执行 {role}")

    panel = InvariantRefereePanel(
        log, voters={"validator": _validator,
                     "risk_guard": _must_not_run,
                     "position_reviewer": _must_not_run})
    votes = panel.evaluate({"hid": "h1", "expression": "x"}, {})

    assert [v.role for v in votes] == list(REFEREE_ORDER)
    assert votes[0].admitted is False
    assert all(v.executed is False and "短路未执行" in v.reason
               for v in votes[1:])
    short = [e for e in log.events if e.event_type == REFEREE_SHORT_CIRCUIT]
    assert short[0].payload["stopped_at"] == "validator"
    assert short[0].payload["skipped_roles"] == list(REFEREE_ORDER[1:])


def test_referee_panel_all_pass_has_no_short_circuit(tmp_path):
    """负向对照：三票全通过时不得写短路事件。"""
    log = _log(tmp_path)
    panel = InvariantRefereePanel(log)
    votes = panel.evaluate({"hid": "h2", "expression": "rank(volume)"}, {})
    assert all(v.admitted and v.executed for v in votes)
    assert not [e for e in log.events if e.event_type == REFEREE_SHORT_CIRCUIT]
    assert len([e for e in log.events
                if e.event_type == REFEREE_VOTE_CAST]) == 3


def test_referee_node_is_in_pipeline(tmp_path):
    orch, log = _pipeline(tmp_path)
    orch.run(1, total_budget=2, batch_id="referee-batch")
    assert any(e.event_type == SAGA_STEP_STARTED
               and e.payload["step"] == "l5_invariant_referees"
               for e in log.events)


# ----------------------------------------------------------------------
# G5：agent-hop trace
# ----------------------------------------------------------------------
def test_agent_hop_spans_only_reference_events(tmp_path):
    from quant_swarm.core.observability.tracer import get_tracer

    orch, log = _pipeline(tmp_path)
    orch.run(1, total_budget=2, batch_id="trace-batch")

    started = [e for e in log.events if e.event_type == AGENT_HOP_STARTED]
    completed = [e for e in log.events if e.event_type == AGENT_HOP_COMPLETED]
    assert started and completed
    assert {"analyst_technical", "analyst_fundamental", "debate", "codegen"} \
        <= {e.payload["role"] for e in started}

    spans = get_tracer().get_spans()
    trace_ids = {e.payload["trace_id"] for e in started}
    hop_spans = [s for s in spans
                 if s.name.startswith("agent_hop:") and s.trace_id in trace_ids]
    assert hop_spans
    assert all(s.event_log_ref for s in hop_spans), "span 必须挂 event_ref"
    hashes = {e.content_hash for e in log.events}
    assert all(s.event_log_ref in hashes for s in hop_spans)
    assert all(s.attributes.get("hid") and s.attributes.get("agent_role")
               for s in hop_spans)


def test_tracer_has_no_duplicated_definitions():
    """负向对照：tracer.py 曾被重复写入两遍，Span/Tracer 只能各定义一次。"""
    from pathlib import Path
    import importlib
    # G6：真相源已迁 qledger，旧路径是 shim；读真相源文件防重复定义。
    tracer_mod = importlib.import_module("qledger.observability.tracer")
    src = Path(tracer_mod.__file__).read_text(encoding="utf-8")
    assert src.count("class Span:") == 1
    assert src.count("class Tracer:") == 1

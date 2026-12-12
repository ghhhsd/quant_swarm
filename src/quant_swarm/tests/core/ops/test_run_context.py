"""RunContext 统一运维门面测试（v2 §7 阶段 5）。

核心不变量（可失败断言 + 负向对照）：
1. 成本/trace 用三态表达，禁止静默返回 0 / None。
2. STUB 世界成本强制 Unavailable（假输出不计真机账，对齐 v6.0 纪律）。
3. 成本是「本次运行」边界（不是 CostTracker 的全局当日累计）。
4. close 写 run_context_closed 事件，摘要含模式指纹 + trace_id + span 数。
5. 委托整合：金额计算走 CostTracker、span 走 Tracer（不重造）。
"""
from __future__ import annotations

import pytest

from quant_swarm.core import events as flow_events
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.llm.cost_tracker import CostTracker
from quant_swarm.core.ops import RunContext, close_context
from quant_swarm.core.runmode import RuntimeMode, RunMode
from quant_swarm.core.tristate import Some, Missing, Unavailable


def _real_mode() -> RuntimeMode:
    return RuntimeMode(mode=RunMode.REAL, providers=frozenset({"deepseek"}))


# ---------------------------------------------------------------------------
# 1. 三态语义（禁止静默 0/None）
# ---------------------------------------------------------------------------
def test_real_no_calls_cost_is_missing(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    ctx = RunContext(_real_mode(), log, run_id="r1")
    cost = ctx.cost()
    assert isinstance(cost, Missing), "无调用必须是 Missing，不能静默 0"


def test_stub_cost_is_unavailable(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    ctx = RunContext(RuntimeMode(mode=RunMode.STUB), log, run_id="r1")
    ctx.record_call("deepseek", 1000, 500, role="narrator")
    cost = ctx.cost()
    assert isinstance(cost, Unavailable), "STUB 世界成本必须 Unavailable（不计真机账）"
    assert "STUB" in cost.reason


def test_real_with_calls_cost_is_some(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    ctx = RunContext(_real_mode(), log, run_id="r1")
    ctx.record_call("deepseek", 1000, 500, role="narrator")
    cost = ctx.cost()
    assert isinstance(cost, Some)
    assert cost.value > 0


def test_trace_tristate(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    ctx = RunContext(_real_mode(), log, run_id="r1")
    assert isinstance(ctx.trace(), Missing), "无 span 必须 Missing"
    ctx.record_call("deepseek", 10, 10)
    assert isinstance(ctx.trace(), Some)


# ---------------------------------------------------------------------------
# 2. 本次运行边界（不是全局当日累计）——负向对照
# ---------------------------------------------------------------------------
def test_cost_is_per_run_not_global_daily(tmp_path):
    """注入一个已有全局累计的 tracker，本次运行成本仍只算自己的。"""
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    tracker = CostTracker()
    tracker.record("deepseek", 1_000_000, 1_000_000)  # 全局先记一大笔
    global_total = tracker.total_spent_today()

    ctx = RunContext(_real_mode(), log, run_id="r1", cost_tracker=tracker)
    ctx.record_call("deepseek", 1000, 500)
    run_cost = ctx.cost()
    assert isinstance(run_cost, Some)
    assert 0 < run_cost.value < global_total, (
        "本次运行成本必须只算本次调用，不能把全局当日累计算进来"
    )


# ---------------------------------------------------------------------------
# 3. close 事件 + 摘要
# ---------------------------------------------------------------------------
def test_close_writes_event_with_summary(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    mode = _real_mode()
    ctx = RunContext(mode, log, run_id="run-x")
    ctx.record_call("deepseek", 100, 50, role="narrator")
    summary = ctx.close()

    assert summary.run_id == "run-x"
    assert summary.mode == "real"
    assert summary.mode_fingerprint == mode.fingerprint()
    assert summary.n_calls == 1
    assert summary.n_spans == 1

    events = [e for e in log.query()
              if e.event_type == flow_events.RUN_CONTEXT_CLOSED]
    assert len(events) == 1
    payload = events[0].payload
    assert payload["run_id"] == "run-x"
    assert payload["trace_id"] == summary.trace_id
    assert payload["mode_fingerprint"] == mode.fingerprint()
    assert payload["n_calls"] == 1
    assert payload["cost_state"] == "Some"


def test_stub_close_cost_state_unavailable(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    ctx = RunContext(RuntimeMode(mode=RunMode.STUB), log, run_id="s1")
    ctx.record_call("deepseek", 100, 50)
    summary = ctx.close()
    assert summary.to_dict()["cost_state"] == "Unavailable"
    assert summary.to_dict()["total_cost_cny"] is None


def test_close_twice_rejected(tmp_path):
    """重复 close 必须拒绝（负向对照，防事件重复落地）。"""
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    ctx = RunContext(_real_mode(), log, run_id="r1")
    ctx.close()
    with pytest.raises(RuntimeError, match="已 close"):
        close_context(ctx)


def test_call_after_close_rejected(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    ctx = RunContext(_real_mode(), log, run_id="r1")
    ctx.close()
    with pytest.raises(RuntimeError, match="已 close"):
        ctx.record_call("deepseek", 1, 1)


# ---------------------------------------------------------------------------
# 4. 委托整合：span 只引用 event_ref（OTel 红线）
# ---------------------------------------------------------------------------
def test_span_references_event_ref(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    ctx = RunContext(_real_mode(), log, run_id="r1")
    span_id = ctx.record_call("deepseek", 10, 10,
                              role="narrator", event_ref="evt-42")
    spans = ctx._tracer.get_spans()
    assert len(spans) == 1
    assert spans[0].span_id == span_id
    assert spans[0].event_log_ref == "evt-42"  # 只引用，不持有权威数据
    assert spans[0].attributes["mode"] == "real"
    assert spans[0].attributes["role"] == "narrator"

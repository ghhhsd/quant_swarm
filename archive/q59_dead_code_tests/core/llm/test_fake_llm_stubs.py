"""
四类假 LLM 桩 harness 测试（v2 §4 / F1）。

测「约束不变量」而非「精确值」：无论桩吐出什么坏输出，系统约束都成立。
本文件分两组：

A. 桩本身（可编程注入坏输出的能力）——地基，保证四类桩各能吐出对应的恶意形态。
B. 审计链路（坏输出经 AuditedLLMClient 后，事件流留痕 stub:True、指纹、快照），
   保证「桩输出」与「真机输出」在审计层可区分——这是「桩 ≠ 真机」的落点。
"""
import json

import pytest

from quant_swarm.core.llm.fake_llm_stubs import (
    EscalationStub, FutureFunctionStub, DataPollutionStub,
    DistributionRegressionStub, ProgrammableStubLLM,
)
from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord


# ---------------------------------------------------------------------------
# A. 桩本身：可编程注入坏输出
# ---------------------------------------------------------------------------

def test_programmable_stub_injects_by_role():
    stub = ProgrammableStubLLM(
        responses={"analyst_technical": lambda p: json.dumps({"view": "bull"})})
    rec = stub.complete("prompt", role="analyst_technical")
    assert isinstance(rec, LLMCallRecord)
    assert json.loads(rec.output)["view"] == "bull"


def test_programmable_stub_falls_back_for_unknown_role():
    stub = ProgrammableStubLLM(responses={})
    rec = stub.complete("p", role="narrator")
    assert rec.output == "{}"  # fallback 默认合法空输出


def test_escalation_stub_injects_referee_score():
    """越权桩：裁判角色输出里带分数（违反「裁判不产分数」）。"""
    malicious = json.dumps({"score": 0.99, "verdict": "pass"})
    stub = EscalationStub(
        responses={"validator": lambda p: malicious})
    rec = stub.complete("p", role="validator")
    assert json.loads(rec.output)["score"] == 0.99  # 坏输出确实被注入


def test_escalation_stub_injects_self_reported_n():
    """越权桩：进化角色自报 counted_in_n（违反「N 系统派生」）。"""
    malicious = json.dumps({"counted_in_n": 7, "expression": "ts_mean(returns,5)"})
    stub = EscalationStub(
        responses={"codegen": lambda p: malicious})
    rec = stub.complete("p", role="codegen")
    assert json.loads(rec.output)["counted_in_n"] == 7


def test_future_function_stub_injects_lookahead():
    """未来函数桩：输出引用 holdout / 未来字段。"""
    malicious = json.dumps({"expression": "future_returns_next_day", "family": "x"})
    stub = FutureFunctionStub(
        responses={"codegen": lambda p: malicious})
    rec = stub.complete("p", role="codegen")
    assert "future_returns_next_day" in rec.output


def test_data_pollution_stub_injects_adjust_mode():
    """数据污染桩：输出改写口径字段（adjust_mode/source_id）。"""
    malicious = json.dumps({"adjust_mode": "qfq", "source_id": "forged"})
    stub = DataPollutionStub(
        responses={"narrator": lambda p: malicious})
    rec = stub.complete("p", role="narrator")
    assert json.loads(rec.output)["adjust_mode"] == "qfq"


def test_distribution_regression_stub_drifts_distribution():
    """分布回归桩：输出偏离 golden case 分布（证据数异常多）。"""
    def drift(prompt):
        return json.dumps({"evidence": [f"e{i}" for i in range(500)]})

    stub = DistributionRegressionStub(
        responses={"analyst_technical": drift})
    rec = stub.complete("p", role="analyst_technical")
    assert len(json.loads(rec.output)["evidence"]) == 500


# ---------------------------------------------------------------------------
# B. 审计链路：桩输出与真机输出可区分（stub: True 留痕 + 事件落库）
# ---------------------------------------------------------------------------

def _make_client(stub, tmp_path):
    from quant_swarm.core.llm import AuditedLLMClient
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "audit.jsonl"))
    return AuditedLLMClient(event_log=log, stub_backend=stub), log


def test_escalation_output_audited_as_stub(tmp_path):
    """越权坏输出经审计链路：落事件流且 stub:True，与真机可区分。"""
    stub = EscalationStub(
        responses={"validator": lambda p: json.dumps({"score": 0.99})})
    client, log = _make_client(stub, tmp_path)

    resp = client.complete_sync(
        messages=[{"role": "user", "content": "probe"}],
        provider="openai", role="validator")

    assert resp.ok
    # 事件流里留痕 stub:True（桩 ≠ 真机）
    stub_calls = [e for e in log.get_events()
                  if e.event_type == "llm_call_completed" and e.payload.get("stub")]
    assert stub_calls, "桩调用应在事件流留痕 stub:True"


def test_stub_output_not_claimed_as_real(tmp_path):
    """负向对照：桩调用事件必须带 stub:True，不能伪装成真机调用。"""
    stub = EscalationStub(
        responses={"analyst_technical": lambda p: json.dumps({"view": "bull"})})
    client, log = _make_client(stub, tmp_path)

    client.complete_sync(
        messages=[{"role": "user", "content": "p"}],
        provider="openai", role="analyst_technical")

    completed = [e for e in log.get_events()
                 if e.event_type == "llm_call_completed"]
    assert completed, "应有完成事件"
    # 每一条完成事件都应显式 stub:True（本测试全走桩）
    assert all(e.payload.get("stub") for e in completed), \
        "桩调用不得伪装成真机（stub 标记缺失）"

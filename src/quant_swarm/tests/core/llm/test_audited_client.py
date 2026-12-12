"""AuditedLLMClient 测试（v5.5：对齐统一内核接口）。

覆盖：
1. 请求指纹计算（确定性 + 参数敏感）
2. 快照保存 / 加载
3. 防御性结构化解析
4. 限流器
5. 桩后端 complete_sync 的审计链路（成功 / 失败）
6. 同步门面在事件循环内拒绝调用
"""
import asyncio

import pytest

from quant_swarm.core.llm import (
    RequestFingerprint, SnapshotStore, DefensiveParser, ParseError,
    RateLimiter, Priority, AuditedLLMClient, LLMResponse, create_llm_client,
)
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient


class _StubLLM:
    """测试用桩 LLM（旧 LLMClient 接口，作为审计内核的 stub_backend）。"""
    def __init__(self, output="ok", fail=False):
        self.output = output
        self.fail = fail

    def complete(self, prompt, role="stub", temperature=0.7, **kwargs):
        if self.fail:
            raise RuntimeError("stub failure")
        from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord
        return LLMCallRecord(
            agent_role=role, model="stub", temperature=temperature,
            prompt=prompt, output=self.output,
            tokens_in=10, tokens_out=10, seed=42,
        )


def test_fingerprint_compute():
    fp = RequestFingerprint.compute(
        "openai", "gpt-4", [{"role": "user", "content": "hi"}],
        {"temperature": 0.7},
    )
    assert len(fp.combined_hash) == 64
    fp2 = RequestFingerprint.compute(
        "openai", "gpt-4", [{"role": "user", "content": "hi"}],
        {"temperature": 0.7},
    )
    assert fp.combined_hash == fp2.combined_hash


def test_fingerprint_differs_on_params():
    fp1 = RequestFingerprint.compute(
        "openai", "gpt-4", [], {"temperature": 0.7})
    fp2 = RequestFingerprint.compute(
        "openai", "gpt-4", [], {"temperature": 0.9})
    assert fp1.combined_hash != fp2.combined_hash


def test_snapshot_store(tmp_path):
    store = SnapshotStore(str(tmp_path / "snapshots"))
    ref = store.put_request("fp123", {"model": "gpt-4"})
    loaded = store.load(ref)
    assert loaded["model"] == "gpt-4"
    ref2 = store.put_response("fp123", {"output": "hi"})
    assert store.load(ref2)["output"] == "hi"


def test_defensive_parser_valid():
    parsed = DefensiveParser.parse_structured(
        {"choices": [{"message": {"content": '{"a": 1}'}}]},
        {"type": "object", "properties": {"a": {"type": "integer"}}},
    )
    assert parsed["data"] == {"a": 1}


def test_defensive_parser_invalid():
    with pytest.raises(ParseError):
        DefensiveParser._lenient_json_loads("no json here")


def test_rate_limiter_priority():
    from quant_swarm.core.llm import Priority as P
    assert P.SUPERVISOR < P.ANALYST < P.EXPLORATION


def test_audited_client_success(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    client = AuditedLLMClient(
        event_log=log,
        snapshot_store=SnapshotStore(str(tmp_path / "snapshots")),
        stub_backend=_StubLLM("result"),
    )
    resp = client.complete_sync(
        messages=[{"role": "user", "content": "hi"}],
        provider="openai", trace_id="t1",
    )
    assert resp.ok
    assert resp.output == "result"
    assert resp.fingerprint
    assert resp.snapshot_ref
    assert len(log.query("llm_call_initiated")) == 1
    assert len(log.query("llm_call_completed")) == 1


def test_audited_client_failure(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    client = AuditedLLMClient(
        event_log=log,
        snapshot_store=SnapshotStore(str(tmp_path / "snapshots")),
        stub_backend=_StubLLM(fail=True),
    )
    resp = client.complete_sync(
        messages=[{"role": "user", "content": "hi"}],
        provider="openai", trace_id="t2",
    )
    assert not resp.ok
    assert "stub failure" in resp.error
    assert len(log.query("llm_call_failed")) == 1


def test_complete_sync_rejects_running_loop(tmp_path):
    client = AuditedLLMClient(
        event_log=SqliteEventLog(str(tmp_path / "events.jsonl")),
        stub_backend=_StubLLM("x"),
    )

    async def inner():
        with pytest.raises(RuntimeError, match="事件循环"):
            client.complete_sync(
                messages=[{"role": "user", "content": "hi"}],
                provider="openai",
            )

    asyncio.run(inner())


def test_factory_default_provider(tmp_event_log, ):
    client = create_llm_client(event_log=tmp_event_log)
    assert isinstance(client, AuditedLLMClient)
    assert client.default_provider in ("openai", "deepseek", "qwen")

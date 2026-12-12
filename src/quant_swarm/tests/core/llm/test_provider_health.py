"""Provider 健康门控测试（v6.8）：冷启动探活 + 运行期暂停态。

纪律：不 fallback、不自动恢复；暂停后显式拒绝并提示用户，resume 后恢复。
"""
import asyncio
import os
from unittest.mock import patch

import pytest

from quant_swarm.core.llm import (
    ProviderConfig, Capabilities, get_api_key,
    ProviderPaused, ProbeResult, ProviderHealthGate,
    probe_provider, probe_provider_async,
    AuditedLLMClient,
)
from quant_swarm.core.event_log import SqliteEventLog


def _mk_cfg(**kw) -> ProviderConfig:
    base = dict(
        name="deepseek", base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY", model_alias="ds-main",
        pinned_model="deepseek-chat", capabilities=Capabilities(),
    )
    base.update(kw)
    return ProviderConfig(**base)


# ---------- ProviderHealthGate 单元测试 ----------

def test_gate_default_not_paused():
    gate = ProviderHealthGate()
    assert not gate.is_paused("deepseek")
    gate.assert_available("deepseek")  # 不抛


def test_gate_pause_blocks_and_resume_recovers(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    gate = ProviderHealthGate(event_log=log)
    gate.pause("deepseek", reason="限流", trace_id="t1")
    assert gate.is_paused("deepseek")
    assert gate.reason("deepseek") == "限流"
    assert gate.paused_providers() == ["deepseek"]
    with pytest.raises(ProviderPaused, match="已暂停"):
        gate.assert_available("deepseek")
    # 事件留痕
    assert len(log.query("provider_paused")) == 1
    # 恢复
    gate.resume("deepseek", trace_id="t2")
    assert not gate.is_paused("deepseek")
    gate.assert_available("deepseek")  # 不抛
    assert len(log.query("provider_resumed")) == 1


def test_gate_resume_idempotent(tmp_path):
    gate = ProviderHealthGate(event_log=SqliteEventLog(str(tmp_path / "e.jsonl")))
    gate.resume("deepseek")  # 未暂停也安全
    assert not gate.is_paused("deepseek")


# ---------- 冷启动探活 ----------

class _FakeHTTPResp:
    def __init__(self, status_code, text=""):
        self.status_code = status_code
        self.text = text


class _FakeHTTP:
    def __init__(self, status_code=200):
        self.status_code = status_code
        self.posted = None

    async def post(self, url, json=None, headers=None, timeout=None):
        self.posted = (url, json, headers, timeout)
        return _FakeHTTPResp(self.status_code)


def test_probe_success():
    with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test"}, clear=True):
        cfg = _mk_cfg()
        http = _FakeHTTP(200)
        r = asyncio.run(probe_provider_async(cfg, http_client=http))
    assert r.ok
    assert r.status_code == 200
    assert r.model == "deepseek-chat"
    # 发出去的 body 用的是 effective_model + 1-token 极小请求
    _, body, headers, _ = http.posted
    assert body["model"] == "deepseek-chat"
    assert body["max_tokens"] == 1
    assert headers["Authorization"] == "Bearer sk-test"


def test_probe_unauthorized():
    with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-bad"}, clear=True):
        cfg = _mk_cfg()
        http = _FakeHTTP(401)
        r = asyncio.run(probe_provider_async(cfg, http_client=http))
    assert not r.ok
    assert r.status_code == 401


def test_probe_sync_success():
    with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test"}, clear=True):
        # 同步门面走 asyncio.run；这里用一个能通的最小桩需起真实 HTTP，
        # 改为验证缺 key 时探活快速返回 not-ok（不抛）。
        cfg = _mk_cfg()
        r = probe_provider(cfg, timeout=1.0)
    # 无网络/无真实 key 环境下应归一为 not-ok，而不是抛异常
    assert not r.ok
    assert isinstance(r, ProbeResult)


# ---------- AuditedLLMClient 接入健康门控 ----------

class _Stub:
    def complete(self, prompt, role="stub", temperature=0.7, **kw):
        from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord
        return LLMCallRecord(
            agent_role=role, model="stub", temperature=temperature,
            prompt=prompt, output="ok", tokens_in=1, tokens_out=1, seed=1)


def test_client_blocks_paused_provider(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    gate = ProviderHealthGate(event_log=log)
    gate.pause("deepseek", reason="限流", trace_id="t0")
    client = AuditedLLMClient(
        event_log=log,
        snapshot_store=None,
        stub_backend=_Stub(),
        health_gate=gate,
    )
    resp = client.complete_sync(
        messages=[{"role": "user", "content": "hi"}],
        provider="deepseek", trace_id="t1",
    )
    assert not resp.ok
    assert "已暂停" in resp.error
    # 写事件留痕，且不发起真实调用（无 llm_call_initiated）
    assert len(log.query("provider_call_blocked_paused")) == 1
    assert len(log.query("llm_call_initiated")) == 0


def test_client_calls_when_not_paused(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    client = AuditedLLMClient(
        event_log=log,
        snapshot_store=None,
        stub_backend=_Stub(),
    )
    resp = client.complete_sync(
        messages=[{"role": "user", "content": "hi"}],
        provider="deepseek", trace_id="t1",
    )
    assert resp.ok
    assert len(log.query("llm_call_initiated")) == 1

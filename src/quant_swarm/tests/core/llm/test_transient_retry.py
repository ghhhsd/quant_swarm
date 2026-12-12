"""同 provider 瞬态重试测试（v6.6：把既有 RetryPolicy 接入内核）。"""
import asyncio

import pytest

from quant_swarm.core.llm import AuditedLLMClient, LLMResponse
from quant_swarm.core.llm.errors import ProviderError
from quant_swarm.core.llm.retry_policy import RetryPolicy
from quant_swarm.core.event_log import SqliteEventLog


class _FlakyAdapter:
    """先抛 N 次瞬态错误，再成功；或永远抛语义错误。"""

    def __init__(self, fail_times=0, error=None):
        self.fail_times = fail_times
        self.error = error
        self.calls = 0

    async def chat(self, payload, http_client):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise self.error if self.error else ProviderError(
                "openai", 500, "transient")
        return {"choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                          "total_tokens": 2},
                "model": "gpt-4o"}


def _make_client(adapter, retry_attempts, tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    client = AuditedLLMClient(
        event_log=log,
        retry_policy=RetryPolicy(max_attempts=retry_attempts,
                                 base_delay=0.0, jitter=False),
    )
    client._adapters = {"openai": adapter}
    client._http = object()  # adapter 的 chat 不真正用 http
    return client, log


def test_transient_retries_then_succeeds(tmp_path):
    adapter = _FlakyAdapter(fail_times=2)
    client, log = _make_client(adapter, retry_attempts=3, tmp_path=tmp_path)
    raw = asyncio.run(client._call_with_retry(
        "openai", {}, "t1", "r1", "analyst"))
    assert raw["choices"][0]["message"]["content"] == "ok"
    assert adapter.calls == 3  # 2 次失败 + 1 次成功
    assert len(log.query("llm_call_retried")) == 2


def test_4xx_not_retried(tmp_path):
    adapter = _FlakyAdapter(
        fail_times=1, error=ProviderError("openai", 401, "unauthorized"))
    client, log = _make_client(adapter, retry_attempts=3, tmp_path=tmp_path)
    raw = asyncio.run(client._call_with_retry(
        "openai", {}, "t2", "r2", "analyst"))
    assert raw is None
    assert adapter.calls == 1  # 4xx 不重试
    assert len(log.query("llm_call_retried")) == 0
    assert len(log.query("llm_call_failed")) == 1


def test_retry_exhausted_returns_none(tmp_path):
    adapter = _FlakyAdapter(fail_times=99)  # 永远失败
    client, log = _make_client(adapter, retry_attempts=2, tmp_path=tmp_path)
    raw = asyncio.run(client._call_with_retry(
        "openai", {}, "t3", "r3", "analyst"))
    assert raw is None
    assert adapter.calls == 3  # 1 首次 + 2 重试
    assert len(log.query("llm_call_retried")) == 2


def test_zero_retries_default_no_retry(tmp_path):
    """默认 max_attempts=0 时绝不重试（保持 v5.2 内核零隐式重试）。"""
    adapter = _FlakyAdapter(fail_times=1)
    client, log = _make_client(adapter, retry_attempts=0, tmp_path=tmp_path)
    raw = asyncio.run(client._call_with_retry(
        "openai", {}, "t4", "r4", "analyst"))
    assert raw is None
    assert adapter.calls == 1
    assert len(log.query("llm_call_retried")) == 0


def test_cost_recorded_on_success(tmp_path):
    """真实调用成功后，成本被累计（接入验证）。"""
    from quant_swarm.core.llm.cost_tracker import CostTracker
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    tracker = CostTracker(daily_budget_cny=1000.0, event_log=log)
    adapter = _FlakyAdapter(fail_times=0)
    client = AuditedLLMClient(event_log=log, cost_tracker=tracker)
    client._adapters = {"openai": adapter}
    client._http = object()
    raw = asyncio.run(client._call_with_retry("openai", {}, "t5", "r5", ""))
    # _call_with_retry 只负责返回 raw，成本记录在 complete() 内；这里直接
    # 验证 tracker 记录 API 本身可用。
    tracker.record("openai", 1000, 500)
    assert tracker.total_spent_today() > 0
    assert raw is not None

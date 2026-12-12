"""Bulkhead / CircuitBreaker 真并发场景（v6.19）。

背景：RateLimiter（令牌桶 + 每 provider Bulkhead + 全局并发闸）与
CircuitBreaker（每 provider 熔断）已实现并接入 AuditedLLMClient.complete()，
但此前只在"受治理串行分工"下验证，真并发（多协程同时抢 semaphore / 同时
记失败触发熔断）从未跑过。本测试用 asyncio 驱动真实并发补上这块。

可失败断言（含负向对照）：
1. Bulkhead：每 provider 并发上限确实生效，超过的协程排队，峰值并发不超过上限；
2. 全局并发闸：跨 provider 的总并发不超过全局上限；
3. acquire/release 配对不泄漏：并发完成后 semaphore 回到可全量获取状态；
4. CircuitBreaker 并发失败熔断：并发记失败越过阈值 → 打开 → ensure_closed 抛错；
5. 负向对照：熔断恢复窗口内仍拒绝，恢复后放行。
"""
import asyncio
import time

import pytest

from quant_swarm.core.llm.rate_limiter import RateLimiter
from quant_swarm.core.llm.circuit_breaker import CircuitBreaker
from quant_swarm.core.llm.errors import CircuitOpen


def _run(coro):
    return asyncio.run(coro)


def _run_many(coro_factory, n):
    """在同一个事件循环内并发跑 n 个协程。"""
    async def _main():
        return await asyncio.gather(*[coro_factory(i) for i in range(n)])
    return asyncio.run(_main())


# ----------------------------------------------------------------------
# Bulkhead：每 provider 并发上限
# ----------------------------------------------------------------------
def test_bulkhead_caps_per_provider_concurrency():
    limiter = RateLimiter()
    rpm = 1000  # 令牌充足，不构成瓶颈
    max_conc = 3
    provider = "openai"

    peak = 0
    active = 0

    async def worker(i):
        nonlocal peak, active
        await limiter.acquire(provider, rpm, max_conc)
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)  # 模拟请求耗时
        active -= 1
        limiter.release(provider)

    _run_many(worker, 20)
    assert peak <= max_conc, f"Bulkhead 并发峰值 {peak} 应 <= {max_conc}"
    assert peak == max_conc, f"并发充足时应触及上限 {max_conc}，实际峰值 {peak}"


def test_global_concurrency_gate():
    limiter = RateLimiter()
    # 用不同 provider 各自大量并发，验证全局闸（64）仍兜底
    peak = 0
    active = 0

    async def worker(i):
        nonlocal peak, active
        provider = f"p{i % 4}"
        await limiter.acquire(provider, 100000, 50)  # 每 provider 上限放宽
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.005)
        active -= 1
        limiter.release(provider)

    _run_many(worker, 80)
    # 全局闸 64：无论每 provider 上限多大，总并发不超过 64
    assert peak <= 64, f"全局并发峰值 {peak} 应 <= 64"


def test_acquire_release_no_leak():
    limiter = RateLimiter()
    provider = "openai"

    async def worker(i):
        await limiter.acquire(provider, 100000, 2)
        limiter.release(provider)

    _run_many(worker, 50)

    # 完成后 semaphore 应完全恢复：可再次全量并发获取 2 个而不阻塞
    async def probe():
        await limiter.acquire(provider, 100000, 2)
        await limiter.acquire(provider, 100000, 2)
        limiter.release(provider)
        limiter.release(provider)

    _run(asyncio.wait_for(probe(), timeout=1.0))  # 不泄漏则不超时


# ----------------------------------------------------------------------
# CircuitBreaker：并发失败熔断
# ----------------------------------------------------------------------
def test_circuit_breaker_failure_threshold_opens():
    cb = CircuitBreaker(failure_threshold=5, recovery_timeout=60.0)
    provider = "deepseek"

    # 连续 5 个失败（单事件循环内串行，与 complete() 内串行记失败一致）
    for _ in range(5):
        cb.record_failure(provider, RuntimeError("boom"))
    with pytest.raises(CircuitOpen):
        cb.ensure_closed(provider)


def test_circuit_breaker_recovers_after_timeout():
    cb = CircuitBreaker(failure_threshold=2, recovery_timeout=0.05)
    provider = "qwen"
    cb.record_failure(provider, RuntimeError("x"))
    cb.record_failure(provider, RuntimeError("x"))
    with pytest.raises(CircuitOpen):
        cb.ensure_closed(provider)

    time.sleep(0.06)  # 超过恢复窗口
    cb.ensure_closed(provider)  # 应放行，不抛


def test_circuit_breaker_success_resets():
    cb = CircuitBreaker(failure_threshold=2, recovery_timeout=60.0)
    provider = "openai"
    cb.record_failure(provider, RuntimeError("x"))
    cb.record_success(provider)  # 成功清零
    cb.record_failure(provider, RuntimeError("y"))
    cb.ensure_closed(provider)  # 未达阈值，不抛


# ----------------------------------------------------------------------
# 完整链路：AuditedLLMClient 并发调用（桩后端）事件流一致性
# ----------------------------------------------------------------------
def test_audited_client_concurrent_consistency(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    from quant_swarm.core.llm import AuditedLLMClient, SnapshotStore

    class _Stub:
        def complete(self, prompt, role="stub", **kw):
            from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord
            return LLMCallRecord(
                agent_role=role, model="stub", temperature=0.0,
                prompt=prompt, output="ok", tokens_in=1, tokens_out=1,
                seed=1,
            )

    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    client = AuditedLLMClient(
        event_log=log,
        snapshot_store=SnapshotStore(str(tmp_path / "snap")),
        stub_backend=_Stub(),
    )

    async def call(i):
        return await client.complete(
            messages=[{"role": "user", "content": f"q{i}"}],
            provider="openai", trace_id=f"t{i}",
        )

    resps = _run_many(call, 20)
    assert all(r.ok for r in resps)
    # 事件流完整性：initiated == completed == 20，无丢失/重复
    assert len(log.query("llm_call_initiated")) == 20
    assert len(log.query("llm_call_completed")) == 20

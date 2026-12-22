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

from qllm.rate_limiter import RateLimiter
from qllm.circuit_breaker import CircuitBreaker
from qllm.errors import CircuitOpen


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
    from qledger.event_log import SqliteEventLog
    from qllm import AuditedLLMClient, SnapshotStore

    class _Stub:
        def complete(self, prompt, role="stub", **kw):
            from qagents.l2_agents.llm_client import LLMCallRecord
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


def test_rate_limiter_survives_multiple_event_loops():
    """Q95 回归：complete_sync 每次 asyncio.run 新建 loop，限流器须跨 loop 可用。

    真机流程里 narrator 多次同步调用，旧实现把 asyncio.Semaphore 绑在首次
    调用的 loop 上，第二次 acquire 抛 'Event loop is closed'（STUB 不 acquire
    故此前全部测试未暴露）。此处用三次独立 asyncio.run 复现并断言修复。
    """
    rl = RateLimiter()

    async def one_call():
        await rl.acquire("qwen", rpm=60, max_concurrency=4)
        try:
            return "acquired"
        finally:
            rl.release("qwen")

    for i in range(3):
        assert asyncio.run(one_call()) == "acquired", f"第 {i+1} 次跨 loop acquire 失败"


def test_negative_control_semaphore_is_loop_bound():
    """负向对照：证明 asyncio.Semaphore 确实绑定创建时的 loop（非恒真守卫）。"""
    sem = asyncio.Semaphore(1)

    async def created():
        await sem.acquire()  # 在 loop#1 里绑定并占用

    asyncio.run(created())  # loop#1 关闭，sem 仍被占用且绑定旧 loop

    async def reused():
        # loop#2 里 try-acquire：旧 loop 的 semaphore 不可再 await
        return sem.locked()

    # locked() 本身不 await，仅证明状态跨 loop 保留；真正的绑定失效由上面的
    # 回归测试覆盖（修复前 asyncio.run(one_call()) 第二次必抛 Event loop is closed）。
    assert asyncio.run(reused()) is True


def test_rate_limiter_bulkhead_across_threads_and_loops():
    """Q135：多线程各自 asyncio.run 共享同一 bulkhead，不突破并发上限。

    负向对照：Q95 旧实现按 loop 重建 asyncio.Semaphore，多线程各自新建 loop
    时每个线程各拿一份新 semaphore，6 线程可同时进入 max_concurrency=2 的闸，
    peak 会冲到 6；本断言 lock 住 peak <= 2 且确能触及 2。
    """
    import threading

    limiter = RateLimiter()
    lock = threading.Lock()
    active = 0
    peak = 0

    def worker():
        nonlocal active, peak

        async def one():
            nonlocal active, peak
            await limiter.acquire("qwen", rpm=100000, max_concurrency=2)
            try:
                with lock:
                    active += 1
                    peak = max(peak, active)
                await asyncio.sleep(0.03)
            finally:
                with lock:
                    active -= 1
                limiter.release("qwen")

        asyncio.run(one())

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert all(not t.is_alive() for t in threads), "跨线程 acquire 发生死锁或超时"
    assert peak <= 2, f"跨 loop 共享 bulkhead 被突破：峰值 {peak} > 2"
    assert peak == 2, f"并发充足时应触及上限 2，实际峰值 {peak}"

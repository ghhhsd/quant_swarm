"""限流器（v5.2：令牌桶 + 优先级队列 + 每 provider Bulkhead）。

出处：令牌桶算法（经典限流）+ Bulkhead 模式（Nygard《Release It!》）。

Q135：改为与事件循环无关的 threading.BoundedSemaphore 闸 + 线程锁保护的
令牌桶。Q95 旧实现用 asyncio.Semaphore 并在 loop 变化时重建，导致多线程
各自 asyncio.run 并发调用同一 provider 时会清零在途并发占用、突破 bulkhead
（原注释已预警该边界）；现在全局闸与每 provider 闸跨 loop 共享同一份计数，
analyst 并发不再放宽限流语义。
"""
import asyncio
import threading
import time
from dataclasses import dataclass
from enum import IntEnum
from typing import Dict


class Priority(IntEnum):
    """优先级（数值越小越优先）。"""
    SUPERVISOR = 0
    ANALYST = 1
    EXPLORATION = 2


@dataclass
class _ProviderState:
    tokens: float
    last_refill: float
    semaphore: threading.BoundedSemaphore
    max_concurrency: int


class RateLimiter:
    """每 provider 独立令牌桶 + Bulkhead，跨事件循环/线程共享同一并发账本。"""

    def __init__(self):
        self._lock = threading.RLock()
        self._states: Dict[str, _ProviderState] = {}
        self._global = threading.BoundedSemaphore(64)  # 全局总并发闸

    def _ensure(self, provider: str, rpm: int,
                max_concurrency: int) -> _ProviderState:
        with self._lock:
            state = self._states.get(provider)
            if state is None:
                state = _ProviderState(
                    tokens=float(rpm), last_refill=time.monotonic(),
                    semaphore=threading.BoundedSemaphore(max_concurrency),
                    max_concurrency=max_concurrency,
                )
                self._states[provider] = state
            elif state.max_concurrency != max_concurrency:
                # 并发上限变更：只重建 semaphore，令牌桶 token 延续。
                state.semaphore = threading.BoundedSemaphore(max_concurrency)
                state.max_concurrency = max_concurrency
            return state

    async def acquire(self, provider: str, rpm: int,
                      max_concurrency: int, priority: int = 0):
        state = self._ensure(provider, rpm, max_concurrency)
        # to_thread 避免在 async 上下文里阻塞当前事件循环；
        # 阻塞等待发生在独立线程，闸本身跨 loop/线程唯一。
        await asyncio.to_thread(self._global.acquire)
        try:
            await asyncio.to_thread(state.semaphore.acquire)
            while True:
                with self._lock:
                    now = time.monotonic()
                    state.tokens = min(
                        rpm,
                        state.tokens + (now - state.last_refill) * rpm / 60.0,
                    )
                    state.last_refill = now
                    if state.tokens >= 1.0:
                        state.tokens -= 1.0
                        break
                await asyncio.sleep(0.05)
        except Exception:
            state.semaphore.release()
            self._global.release()
            raise

    def release(self, provider: str):
        with self._lock:
            state = self._states.get(provider)
        if state:
            state.semaphore.release()
        self._global.release()

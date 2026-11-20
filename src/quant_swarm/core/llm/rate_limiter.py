"""限流器（v5.2：令牌桶 + 优先级队列 + 每 provider Bulkhead）。

出处：令牌桶算法（经典限流）+ Bulkhead 模式（Nygard《Release It!》）。
"""
import asyncio
import time
from dataclasses import dataclass
from enum import IntEnum
from typing import Dict, Optional


class Priority(IntEnum):
    """优先级（数值越小越优先）。"""
    SUPERVISOR = 0
    ANALYST = 1
    EXPLORATION = 2


@dataclass
class _ProviderState:
    tokens: float
    last_refill: float
    semaphore: asyncio.Semaphore


class RateLimiter:
    """每 provider 独立令牌桶 + Bulkhead。"""

    def __init__(self):
        self._states: Dict[str, _ProviderState] = {}
        self._global = asyncio.Semaphore(64)  # 全局总并发闸

    def _ensure(self, provider: str, rpm: int, max_concurrency: int) -> _ProviderState:
        if provider not in self._states:
            self._states[provider] = _ProviderState(
                tokens=float(rpm), last_refill=time.monotonic(),
                semaphore=asyncio.Semaphore(max_concurrency),
            )
        return self._states[provider]

    async def acquire(self, provider: str, rpm: int,
                      max_concurrency: int, priority: int = 0):
        state = self._ensure(provider, rpm, max_concurrency)
        await self._global.acquire()
        try:
            await state.semaphore.acquire()
            # 令牌桶（高优先级可优先插队，本实现简化为 FIFO + 令牌）
            while True:
                now = time.monotonic()
                state.tokens = min(rpm, state.tokens + (now - state.last_refill) * rpm / 60.0)
                state.last_refill = now
                if state.tokens >= 1.0:
                    state.tokens -= 1.0
                    break
                await asyncio.sleep(0.05)
        except Exception:
            self._global.release()
            raise

    def release(self, provider: str):
        state = self._states.get(provider)
        if state:
            state.semaphore.release()
        self._global.release()
"""限流器（v5.2：令牌桶 + 优先级 + 每 provider Bulkhead）。

关键设计：
1. 每 provider 一个令牌桶（rpm）+ 一个信号量（max_concurrency），互不串扰。
2. 优先级队列：Supervisor / 统计门请求高于探索类 Agent。
3. 全局总并发闸：防蜂群爆发。
"""
import threading
import time
from contextlib import asynccontextmanager
from enum import IntEnum
from typing import Dict


class Priority(IntEnum):
    """优先级（数值越小越优先）。"""
    SUPERVISOR = 0      # Supervisor / VaG 门控
    ANALYST = 1
    EXPLORATION = 2


class RateLimiter:
    """限流器（令牌桶 + 每 provider Bulkhead）。"""

    def __init__(self, global_max_concurrency: int = 64):
        self._tokens: Dict[str, float] = {}
        self._last_refill: Dict[str, float] = {}
        self._semaphores: Dict[str, threading.Semaphore] = {}
        self._lock = threading.Lock()
        self._global_semaphore = threading.Semaphore(global_max_concurrency)

    def configure_provider(self, name: str, rpm: int,
                           max_concurrency: int) -> None:
        """配置 provider 的限流参数。"""
        with self._lock:
            self._tokens[name] = float(rpm)
            self._last_refill[name] = time.time()
            self._semaphores[name] = threading.Semaphore(max_concurrency)

    def acquire_token(self, provider: str, rpm: int) -> bool:
        """获取令牌（非阻塞）。"""
        with self._lock:
            now = time.time()
            last = self._last_refill.get(provider, now)
            current = self._tokens.get(provider, float(rpm))
            current = min(float(rpm), current + (now - last) * rpm / 60.0)
            self._last_refill[provider] = now
            if current >= 1.0:
                self._tokens[provider] = current - 1.0
                return True
            self._tokens[provider] = current
            return False

    def acquire_concurrency(self, provider: str) -> bool:
        """获取 provider 并发槽（非阻塞）。"""
        sem = self._semaphores.get(provider)
        if sem is None:
            return True
        return sem.acquire(blocking=False)

    def release_concurrency(self, provider: str) -> None:
        sem = self._semaphores.get(provider)
        if sem is not None:
            sem.release()

    @asynccontextmanager
    async def acquire(self, provider: str, priority: int = 0):
        """
        异步获取（同步实现，兼容 async with）。

        注意：真实实现应该用 asyncio.Semaphore + 优先级队列。
        """
        # TODO(v5.3): 用 asyncio.Semaphore + 优先级队列替换 threading
        #   - 为什么现在不做: 当前测试用同步桩，未跑真并发。
        #   - 预期补的阶段: P1
        #   - 关联组件: AuditedLLMClient
        acquired_global = self._global_semaphore.acquire(blocking=False)
        if not acquired_global:
            raise RuntimeError("全局并发闸已满")
        try:
            yield
        finally:
            self._global_semaphore.release()
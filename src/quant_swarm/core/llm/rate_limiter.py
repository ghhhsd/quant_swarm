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
    max_concurrency: int
    loop: asyncio.AbstractEventLoop


class RateLimiter:
    """每 provider 独立令牌桶 + Bulkhead。

    asyncio.Semaphore 自 Python 3.10 起绑定创建时的事件循环。同步门面
    ``complete_sync`` 每次用 ``asyncio.run`` 新建循环；若 semaphore 在第一次
    调用的循环里创建，第二次调用 acquire 时就抛 ``Event loop is closed``
    （真机多轮调用必现，STUB 不 acquire 故此前未暴露，Q95）。此处检测 loop
    变化就重建 semaphore（保留令牌桶 token 状态与并发上限），使限流器跨
    多次 asyncio.run 可用；同一 loop 内行为完全不变。

    已知边界（Q96 接受评审 C2）：重建 semaphore 会清零**在途并发占用计数**，
    令牌桶 token 与 rpm 维度不受影响。当前同步门面是串行调用，故不会突破
    bulkhead；若将来多线程各自 asyncio.run 并发调用同一 provider，需改为与
    事件循环无关的计数（threading.Semaphore 或集中式账本），不能依赖本重建逻辑。
    """

    def __init__(self):
        self._states: Dict[str, _ProviderState] = {}
        self._global: Optional[asyncio.Semaphore] = None
        self._global_loop: Optional[asyncio.AbstractEventLoop] = None

    @staticmethod
    def _current_loop() -> asyncio.AbstractEventLoop:
        return asyncio.get_running_loop()

    def _ensure_global(self, loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
        if self._global is None or self._global_loop is not loop:
            self._global = asyncio.Semaphore(64)  # 全局总并发闸
            self._global_loop = loop
        return self._global

    def _ensure(self, provider: str, rpm: int, max_concurrency: int,
                loop: asyncio.AbstractEventLoop) -> _ProviderState:
        state = self._states.get(provider)
        if state is None:
            state = _ProviderState(
                tokens=float(rpm), last_refill=time.monotonic(),
                semaphore=asyncio.Semaphore(max_concurrency),
                max_concurrency=max_concurrency, loop=loop,
            )
            self._states[provider] = state
        elif state.loop is not loop or state.max_concurrency != max_concurrency:
            # 换了事件循环（或并发上限变更）：只重建 semaphore，token 延续。
            state.semaphore = asyncio.Semaphore(max_concurrency)
            state.max_concurrency = max_concurrency
            state.loop = loop
        return state

    async def acquire(self, provider: str, rpm: int,
                      max_concurrency: int, priority: int = 0):
        loop = self._current_loop()
        state = self._ensure(provider, rpm, max_concurrency, loop)
        global_sem = self._ensure_global(loop)
        await global_sem.acquire()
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
        # acquire 已确保 _global 绑定当前 loop；release 与 acquire 同 loop，
        # 用 _ensure_global 兜底防 loop 漂移后误 release 旧 semaphore。
        try:
            loop = self._current_loop()
            self._ensure_global(loop).release()
        except RuntimeError:  # 无 running loop 的旧调用方：释放已绑定的那个
            if self._global is not None:
                self._global.release()
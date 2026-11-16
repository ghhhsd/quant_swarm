"""令牌桶 + 优先级队列（v5.1）。"""
import threading
import time
from enum import IntEnum
from typing import Dict


class Priority(IntEnum):
    """优先级。"""
    SUPERVISOR = 0  # Supervisor / VaG 门控
    ANALYST = 1
    EXPLORATION = 2


class Throttler:
    """令牌桶限流器（按 endpoint）。"""

    def __init__(self, rate: float = 10.0, capacity: int = 20):
        self.rate = rate
        self.capacity = capacity
        self._tokens: Dict[str, float] = {}
        self._last_refill: Dict[str, float] = {}
        self._lock = threading.Lock()

    def acquire(self, endpoint: str = "default",
                tokens: float = 1.0) -> bool:
        with self._lock:
            now = time.time()
            last = self._last_refill.get(endpoint, now)
            current = self._tokens.get(endpoint, float(self.capacity))
            current = min(self.capacity, current + (now - last) * self.rate)
            self._last_refill[endpoint] = now
            if current >= tokens:
                self._tokens[endpoint] = current - tokens
                return True
            self._tokens[endpoint] = current
            return False
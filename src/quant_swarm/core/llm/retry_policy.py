"""显式重试策略（v5.2：内核零重试，上层显式驱动）。

关键设计：
1. 仅对 429 / 5xx / 超时 / 连接错误重试。
2. 指数退避 + 抖动。
3. 每次重试产生新的 llm_call_initiated 事件，attempt_index 递增。
4. 幂等键 = fingerprint + attempt_index。
5. 4xx（鉴权、参数错、schema 错）永不重试。
"""
import random
from dataclasses import dataclass
from typing import Optional

from quant_swarm.core.llm.errors import ProviderError


@dataclass
class RetryDecision:
    """重试决策。"""
    should_retry: bool
    attempt_index: int
    delay_s: float
    reason: str


class RetryPolicy:
    """显式重试策略。"""

    def __init__(self, max_attempts: int = 3,
                 base_delay: float = 0.5,
                 max_delay: float = 30.0,
                 jitter: bool = True):
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.jitter = jitter

    def decide(self, attempt_index: int,
               exc: Exception) -> RetryDecision:
        """判断是否重试。"""
        # 4xx 永不重试
        if isinstance(exc, ProviderError):
            if 400 <= exc.status_code < 500 and exc.status_code != 429:
                return RetryDecision(
                    False, attempt_index, 0.0,
                    f"4xx 不重试: {exc.status_code}")
        # 其他异常（429 / 5xx / 超时 / 连接错误）可重试
        if attempt_index >= self.max_attempts:
            return RetryDecision(
                False, attempt_index, 0.0,
                f"已达最大重试次数 {self.max_attempts}")
        delay = min(self.max_delay, self.base_delay * (2 ** attempt_index))
        if self.jitter:
            delay *= random.uniform(0.5, 1.5)
        return RetryDecision(
            True, attempt_index + 1, delay,
            f"第 {attempt_index + 1} 次重试")
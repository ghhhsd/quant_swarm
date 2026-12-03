"""每 provider 独立熔断（v5.2）。

设计出处：Michael Nygard《Release It!》
"""
import time
from typing import Dict

from quant_swarm.core.llm.errors import CircuitOpen


class CircuitBreakerOpen(CircuitOpen):
    """熔断打开。"""
    pass


class CircuitBreaker:
    """每 provider 独立熔断。"""

    def __init__(self, failure_threshold: int = 5,
                 recovery_timeout: float = 60.0):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self._state: Dict[str, Dict] = {}

    def _get(self, provider: str) -> Dict:
        if provider not in self._state:
            self._state[provider] = {
                "failures": 0, "open": False, "opened_at": 0.0,
            }
        return self._state[provider]

    def ensure_closed(self, provider: str) -> None:
        """校验熔断器未打开（否则快速失败）。"""
        st = self._get(provider)
        if st["open"]:
            if time.time() - st["opened_at"] > self.recovery_timeout:
                st["open"] = False
                st["failures"] = 0
            else:
                raise CircuitBreakerOpen(f"{provider} 熔断已打开")

    def record_success(self, provider: str) -> None:
        st = self._get(provider)
        st["failures"] = 0
        st["open"] = False

    def record_failure(self, provider: str, exc: Exception) -> None:
        st = self._get(provider)
        st["failures"] += 1
        if st["failures"] >= self.failure_threshold:
            st["open"] = True
            st["opened_at"] = time.time()
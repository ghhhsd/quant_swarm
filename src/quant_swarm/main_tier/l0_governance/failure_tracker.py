"""
五类失败计数与差异化剪枝。
"""
from dataclasses import dataclass, field
from typing import Dict

from quant_swarm.main_tier.l1_favor.failure import FailureType


@dataclass
class FailurePolicy:
    """每类失败的重试上限。"""
    max_retries: Dict[FailureType, int] = field(default_factory=lambda: {
        FailureType.SYNTAX: 3,
        FailureType.LOGIC: 2,
        FailureType.DATA: 2,
        FailureType.BACKTEST: 2,
        FailureType.GATE_REJECTED: 0,
    })


class FailureTracker:
    """
    按"因子 hid + 失败类型"记账。
    """

    def __init__(self, policy: FailurePolicy = None):
        self.policy = policy or FailurePolicy()
        self._counts: Dict[str, Dict[FailureType, int]] = {}
        self._pruned: set = set()

    def record(self, hid: str, failure_type: FailureType) -> bool:
        """记录一次失败。返回 True 表示应剪枝。"""
        if hid in self._pruned:
            return True
        counts = self._counts.setdefault(hid, {})
        counts[failure_type] = counts.get(failure_type, 0) + 1
        limit = self.policy.max_retries.get(failure_type, 2)
        if counts[failure_type] > limit:
            self._pruned.add(hid)
            return True
        return False

    def is_pruned(self, hid: str) -> bool:
        return hid in self._pruned

    def get_counts(self, hid: str) -> Dict[FailureType, int]:
        return dict(self._counts.get(hid, {}))

    def reset(self) -> None:
        self._counts.clear()
        self._pruned.clear()
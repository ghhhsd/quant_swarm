"""
L0 阈值生命周期管理（唯一保留的薄包装）。

职责：
1. 委托 core/threshold_commit.py 做实际 commit。
2. 在 L0 启动轮次时触发 commit，记录轮次语义。
3. 后续轮次幂等复用已 commit 的阈值。
"""
from typing import Optional

from quant_swarm.core.threshold_commit import (
    ThresholdCommitter, ThresholdDerivation, CommittedThreshold,
)
from quant_swarm.core.config import FrozenThresholds
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG


class L0ThresholdLifecycle:
    """L0 阈值生命周期管理（唯一保留的薄包装）。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._committer = ThresholdCommitter(self.event_log)
        self._round_idx = 0

    def commit_for_round(self,
                         round_idx: int,
                         thresholds: FrozenThresholds,
                         derivation: ThresholdDerivation,
                         triggered_by: str) -> CommittedThreshold:
        self._round_idx = round_idx
        committed = self._committer.commit(
            thresholds, derivation,
            governance_context={
                "round_idx": round_idx,
                "triggered_by": triggered_by,
            },
        )
        return committed

    def get_committed(self) -> CommittedThreshold:
        return self._committer.get()

    def is_committed(self) -> bool:
        return self._committer.is_committed()

    def verify(self) -> bool:
        return self._committer.verify()
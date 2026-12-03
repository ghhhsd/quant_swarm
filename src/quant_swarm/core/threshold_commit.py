"""
冻结阈值 commit（v3.1 修正①：推导依据 + 二次拒绝）。

关键设计：
1. commit 不是"提交数字"，而是"提交数字 + 推导依据"。
2. commit hash = sha256(thresholds + derivation)，防"事后改推导依据"。
3. 二次 commit 被拒。
4. verify_integrity() 校验内存层面未被篡改。
"""
from dataclasses import dataclass, asdict
from typing import Dict, Any, Optional
import hashlib
import json
import time

from quant_swarm.core.config import FrozenThresholds
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import THRESHOLD_COMMITTED

class ThresholdViolation(Exception):
    """运行期试图修改已 commit 的阈值。"""
    pass


@dataclass(frozen=True)
class ThresholdDerivation:
    """阈值推导依据。"""
    budget_n: int
    acceptable_fdr: float
    acceptable_dsr: float
    calibration_note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CommittedThreshold:
    """commit 后的阈值快照。"""
    thresholds: FrozenThresholds
    derivation: ThresholdDerivation
    commit_hash: str
    committed_at: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "thresholds": self.thresholds.to_dict(),
            "derivation": self.derivation.to_dict(),
            "commit_hash": self.commit_hash,
            "committed_at": self.committed_at,
        }

    def verify_integrity(self) -> bool:
        expected = self._compute_hash(self.thresholds, self.derivation)
        return expected == self.commit_hash

    @staticmethod
    def _compute_hash(thresholds: FrozenThresholds,
                      derivation: ThresholdDerivation) -> str:
        payload = {
            "thresholds": thresholds.to_dict(),
            "derivation": derivation.to_dict(),
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()


class ThresholdCommitter:
    """阈值 commit 器。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._committed: Optional[CommittedThreshold] = None

    def commit(self,
               thresholds: FrozenThresholds,
               derivation: ThresholdDerivation,
               governance_context: Optional[Dict[str, Any]] = None
               ) -> CommittedThreshold:
        if not thresholds.frozen:
            raise ThresholdViolation("阈值对象必须 frozen=True")
        if self._committed is not None:
            raise ThresholdViolation(
                "阈值已 commit，禁止二次 commit（v3.1 修正①：防事后调整）"
            )

        commit_hash = CommittedThreshold._compute_hash(thresholds, derivation)
        committed = CommittedThreshold(
            thresholds=thresholds,
            derivation=derivation,
            commit_hash=commit_hash,
            committed_at=time.time(),
        )
        self._committed = committed
        payload = committed.to_dict()
        if governance_context:
            payload["governance_context"] = governance_context
        self.event_log.append(THRESHOLD_COMMITTED, payload)
        return committed

    def get(self) -> CommittedThreshold:
        if self._committed is None:
            raise ThresholdViolation("阈值尚未 commit，运行前必须先 commit()")
        return self._committed

    def is_committed(self) -> bool:
        return self._committed is not None

    def verify(self) -> bool:
        if self._committed is None:
            return False
        return self._committed.verify_integrity()
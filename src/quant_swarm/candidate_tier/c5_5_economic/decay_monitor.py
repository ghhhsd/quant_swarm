"""
在线衰减监控。
"""
from dataclasses import dataclass
from enum import Enum
from typing import List, Dict, Optional
import numpy as np
import time

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import DECAY_EVENT

class DecayStatus(str, Enum):
    HEALTHY = "healthy"
    WARNING = "warning"
    DECAYED = "decayed"


@dataclass
class DecayCheckResult:
    fid: str
    status: DecayStatus
    rolling_ic_mean: float
    rolling_ic_std: float
    n_periods_below_zero: int
    threshold_ic: float
    reason: str

    def to_dict(self):
        return {
            "fid": self.fid, "status": self.status.value,
            "rolling_ic_mean": self.rolling_ic_mean,
            "rolling_ic_std": self.rolling_ic_std,
            "n_periods_below_zero": self.n_periods_below_zero,
            "threshold_ic": self.threshold_ic,
            "reason": self.reason,
        }


class DecayMonitor:
    """在线衰减监控。"""

    def __init__(self, ic_threshold: float = 0.0,
                 n_periods_below_zero: int = 3,
                 event_log: Optional[EventLog] = None):
        self.ic_threshold = ic_threshold
        self.n_periods_below_zero = n_periods_below_zero
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._last_monitor: Dict[str, float] = {}

    def check(self, fid: str, rolling_ic: np.ndarray,
              monitor_frequency_days: int) -> DecayCheckResult:
        if monitor_frequency_days <= 0:
            return DecayCheckResult(
                fid=fid, status=DecayStatus.HEALTHY,
                rolling_ic_mean=0.0, rolling_ic_std=0.0,
                n_periods_below_zero=0,
                threshold_ic=self.ic_threshold,
                reason="档位为 REJECT，不监控",
            )

        if len(rolling_ic) == 0:
            return DecayCheckResult(
                fid=fid, status=DecayStatus.HEALTHY,
                rolling_ic_mean=0.0, rolling_ic_std=0.0,
                n_periods_below_zero=0,
                threshold_ic=self.ic_threshold,
                reason="无 IC 数据",
            )

        mean_ic = float(np.mean(rolling_ic))
        std_ic = float(np.std(rolling_ic))
        n_below = int(np.sum(rolling_ic < self.ic_threshold))

        if n_below >= self.n_periods_below_zero:
            status = DecayStatus.DECAYED
            reason = (f"最近 {n_below} 期 IC < {self.ic_threshold}，"
                     f"超过阈值 {self.n_periods_below_zero} 期")
        elif mean_ic < self.ic_threshold * 1.5:
            status = DecayStatus.WARNING
            reason = f"IC 均值 {mean_ic:.4f} 接近阈值 {self.ic_threshold}"
        else:
            status = DecayStatus.HEALTHY
            reason = f"IC 均值 {mean_ic:.4f} 正常"

        result = DecayCheckResult(
            fid=fid, status=status,
            rolling_ic_mean=mean_ic, rolling_ic_std=std_ic,
            n_periods_below_zero=n_below,
            threshold_ic=self.ic_threshold,
            reason=reason,
        )

        if status == DecayStatus.DECAYED:
            self.event_log.append(DECAY_EVENT, result.to_dict())

        self._last_monitor[fid] = time.time()
        return result

    def check_batch(self, ic_series_per_fid: Dict[str, np.ndarray],
                    monitor_frequencies: Dict[str, int]
                    ) -> List[DecayCheckResult]:
        return [
            self.check(fid, ic, monitor_frequencies.get(fid, 30))
            for fid, ic in ic_series_per_fid.items()
        ]
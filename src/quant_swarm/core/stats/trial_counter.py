"""
搜索批次计数器（v3.1 修正①：N 按批次记账）。

关键设计：
1. N 按"搜索批次/演化谱系"记账，不是全局、不是单因子。
2. 记录每次试验的完整信息。
3. N 单调累积（同批次跨轮累积，新批次重置）。
4. 写入事件流。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
import time

from core.stats.result import TrialRecord
from core.event_log import EventLog, GLOBAL_EVENT_LOG


class SearchBatchCounter:
    """
    搜索批次计数器。
    """

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._trials: Dict[str, List[TrialRecord]] = {}

    def record(self, batch_id: str, hid: str,
               net_sharpe: float, n_obs: int) -> TrialRecord:
        """记录一次试验。"""
        records = self._trials.setdefault(batch_id, [])
        trial_index = len(records) + 1
        record = TrialRecord(
            batch_id=batch_id,
            hid=hid,
            trial_index=trial_index,
            net_sharpe=net_sharpe,
            n_obs=n_obs,
            timestamp=time.time(),
        )
        records.append(record)
        self.event_log.append("trial_recorded", record.to_dict())
        return record

    def get_n(self, batch_id: str) -> int:
        """该批次累计试验次数 N。"""
        return len(self._trials.get(batch_id, []))

    def get_records(self, batch_id: str) -> List[TrialRecord]:
        """该批次所有试验记录。"""
        return list(self._trials.get(batch_id, []))

    def get_sharpes(self, batch_id: str) -> List[float]:
        """该批次所有净 Sharpe。"""
        return [r.net_sharpe for r in self._trials.get(batch_id, [])]

    def get_batch_ids(self) -> List[str]:
        return list(self._trials.keys())

    def get_total_trials(self) -> int:
        return sum(len(r) for r in self._trials.values())

    def summary(self) -> Dict:
        return {
            "n_batches": len(self._trials),
            "total_trials": self.get_total_trials(),
            "by_batch": {
                b: len(r) for b, r in self._trials.items()
            },
        }
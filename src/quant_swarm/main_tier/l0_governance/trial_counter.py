"""
试验 N 记账（L0 视角，委托给 core.stats.SearchBatchCounter）。

关键设计：
- 唯一真相源是 SearchBatchCounter。
- L0 的 TrialCounter 只是薄包装，负责与配额同步。
"""
from typing import List, Optional

from core.stats import SearchBatchCounter, TrialRecord
from main_tier.l0_governance.quota import QuotaManager


class TrialCounter:
    """试验 N 记账（L0 薄包装）。"""

    def __init__(self, counter: Optional[SearchBatchCounter] = None,
                 quota: Optional[QuotaManager] = None):
        self._counter = counter or SearchBatchCounter()
        self._quota = quota

    def record_trial(self, batch_id: str, hid: str,
                     net_sharpe: float, n_obs: int,
                     consume_backtest: bool = True) -> TrialRecord:
        """记录一次试验（同时扣回测配额）。"""
        if consume_backtest and self._quota is not None:
            self._quota.consume_backtest(1)
        return self._counter.record(batch_id, hid, net_sharpe, n_obs)

    def get_n(self, batch_id: str) -> int:
        return self._counter.get_n(batch_id)

    def get_records(self, batch_id: str) -> List[TrialRecord]:
        return self._counter.get_records(batch_id)

    def get_sharpes(self, batch_id: str) -> List[float]:
        return self._counter.get_sharpes(batch_id)
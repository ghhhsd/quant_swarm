"""
试验 N 记账（L0 视角，委托给 core.stats.SearchBatchCounter）。

关键设计：
- 唯一真相源是 SearchBatchCounter。
- L0 的 TrialCounter 只是薄包装，负责与配额同步。
- v5.6：新增 screening_level 透传，使"代理筛掉的也计入 N"成为可能。
  为兼容旧调用（4 个位置参数），缺省为 BACKTESTED——旧行为不变。

修复说明：
- 旧实现把 net_sharpe 误传到 screening_level 位置，而
  SearchBatchCounter.record() 第三个位置参数是 screening_level，
  会触发 float.value 的 AttributeError。此处按关键字传参修正。
"""
from typing import List, Optional

from quant_swarm.core.stats import SearchBatchCounter, TrialRecord, ScreeningLevel
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.main_tier.l0_governance.quota import QuotaManager


class TrialCounter:
    """试验 N 记账（L0 薄包装）。"""

    def __init__(self, counter: Optional[SearchBatchCounter] = None,
                 quota: Optional[QuotaManager] = None,
                 *, event_log: SqliteEventLog):
        self._event_log = event_log
        self._counter = counter or SearchBatchCounter(event_log=self._event_log)
        self._quota = quota

    def record_trial(self, batch_id: str, hid: str,
                     net_sharpe: float, n_obs: int,
                     screening_level: ScreeningLevel = ScreeningLevel.BACKTESTED,
                     narrative_hash: str = "", policy_hash: str = "",
                     dedup_skipped: bool = False,
                     consume_backtest: bool = True,
                     provenance: dict = None, mode: str = "production",
                     post_hoc: bool = False,
                     suspected_post_hoc: bool = False,
                     cluster_id: str = "",
                     effect_meta: Optional[dict] = None,
                     effect_scope: Optional[dict] = None) -> TrialRecord:
        """记录一次试验。

        screening_level 缺省为 BACKTESTED 以保持旧调用兼容。
        配额扣减只在回测/准入阶段发生：代理筛与编码属于"成本闸门"，
        不应消耗回测预算。
        """
        if not isinstance(screening_level, ScreeningLevel):
            screening_level = ScreeningLevel(screening_level)
        if (consume_backtest
                and self._quota is not None
                and screening_level in (ScreeningLevel.BACKTESTED,
                                        ScreeningLevel.ADMITTED)):
            self._quota.consume_backtest(1)
        return self._counter.record(
            batch_id=batch_id,
            hid=hid,
            screening_level=screening_level,
            net_sharpe=net_sharpe,
            n_obs=n_obs,
            narrative_hash=narrative_hash,
            policy_hash=policy_hash,
            dedup_skipped=dedup_skipped,
            provenance=provenance, mode=mode,
            post_hoc=post_hoc, suspected_post_hoc=suspected_post_hoc,
            cluster_id=cluster_id,
            effect_meta=effect_meta, effect_scope=effect_scope,
        )

    def get_n(self, batch_id: str) -> int:
        return self._counter.get_n(batch_id)

    def get_effective_n(self, batch_id: str) -> float:
        return self._counter.get_effective_n(batch_id)

    def get_n_acceptance(self, batch_id: str) -> int:
        return self._counter.get_n_acceptance(batch_id)

    def get_records(self, batch_id: str) -> List[TrialRecord]:
        return self._counter.get_records(batch_id)

    def get_sharpes(self, batch_id: str) -> List[float]:
        return self._counter.get_sharpes(batch_id)

"""
搜索批次计数器（v4.2：N 口径按"被统计结果筛过"）。

关键变更（v4.2）：
1. N 不按"层"数，按"凡被任何一层用统计结果筛过的叙事"数。
2. 三层筛选都计入 N：
   - L1 语法/结构筛掉的：不计 N（没看结果，纯合规过滤）
   - 代理打分（子样本 IC）筛掉的：计 N（瞄了一眼样本 IC 并据此淘汰）
   - L2/L5 筛掉的：计 N（进了编码/门控）
3. 叙事提出即记"proposed"事件，但只有"被统计结果筛过"才计入 N。

为什么需要：
- 原来的 trial_counter 数的是"回测试验"。
- 自主挖掘后，如果 N 仍按因子回测计，真实搜索批次被系统性低估，
  FDR 校正不足、假显著因子自动成批放行。
- 代理打分层是"新塞进去的层"，如果它筛掉的叙事不计入 N，
  等于用一个新洞补旧洞。

N 的三个层级：
    Level 0（proposed）：叙事被提出，未做任何统计筛选
    Level 1（proxy_screened）：被代理打分（子样本 IC）筛过
    Level 2（l2_encoded）：进入 L2 编码
    Level 3（backtested）：进入回测
    Level 4（admitted）：通过 L5 门控

N = Level 1 + Level 2 + Level 3 的所有叙事数（去重后）
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set
import time

from core.event_log import EventLog, GLOBAL_EVENT_LOG


class ScreeningLevel(str, Enum):
    """筛选层级。"""
    PROPOSED = "proposed"              # Level 0：提出，未筛
    PROXY_SCREENED = "proxy_screened"  # Level 1：代理打分筛过
    L2_ENCODED = "l2_encoded"          # Level 2：进入 L2 编码
    BACKTESTED = "backtested"          # Level 3：进入回测
    ADMITTED = "admitted"              # Level 4：通过 L5 门控


@dataclass
class TrialRecord:
    """单次试验记录（v4.2：记录筛选层级）。"""
    batch_id: str
    hid: str
    screening_level: str           # 筛选层级
    net_sharpe: Optional[float] = None
    n_obs: int = 0
    timestamp: float = 0.0
    # 代理打分的输入（用于审计）
    proxy_score: Optional[float] = None

    def to_dict(self):
        return {
            "batch_id": self.batch_id,
            "hid": self.hid,
            "screening_level": self.screening_level,
            "net_sharpe": self.net_sharpe,
            "n_obs": self.n_obs,
            "timestamp": self.timestamp,
            "proxy_score": self.proxy_score,
        }


class SearchBatchCounter:
    """
    搜索批次计数器（v4.2）。

    N 口径 = "凡被任何一层用统计结果筛过的叙事数"。

    这意味着：
    - L1 语法/结构筛掉的：不计 N
    - 代理打分筛掉的：计 N
    - L2 编码筛掉的：计 N
    - 回测筛掉的：计 N
    - 门控筛掉的：计 N
    """

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        # batch_id → List[TrialRecord]
        self._trials: Dict[str, List[TrialRecord]] = {}
        # 已计入 N 的 hid 集合（去重）
        self._counted_hids: Dict[str, Set[str]] = {}

    def record(self, batch_id: str, hid: str,
               screening_level: ScreeningLevel,
               net_sharpe: Optional[float] = None,
               n_obs: int = 0,
               proxy_score: Optional[float] = None) -> TrialRecord:
        """
        记录一次试验。

        注意：只有 screening_level >= PROXY_SCREENED 才计入 N。
        PROPOSED 级别只是"提出了"，不计入 N。
        """
        # 记录 trial
        record = TrialRecord(
            batch_id=batch_id,
            hid=hid,
            screening_level=screening_level.value,
            net_sharpe=net_sharpe,
            n_obs=n_obs,
            timestamp=time.time(),
            proxy_score=proxy_score,
        )
        self._trials.setdefault(batch_id, []).append(record)

        # 计入 N（去重）
        if screening_level != ScreeningLevel.PROPOSED:
            self._counted_hids.setdefault(batch_id, set()).add(hid)

        self.event_log.append("trial_recorded", record.to_dict())
        return record

    def get_n(self, batch_id: str) -> int:
        """
        获取该批次的 N。

        N = 被任何一层用统计结果筛过的叙事数（去重）。
        """
        return len(self._counted_hids.get(batch_id, set()))

    def get_n_by_level(self, batch_id: str) -> Dict[str, int]:
        """按筛选层级统计 N（用于审计）。"""
        counts: Dict[str, int] = {}
        for record in self._trials.get(batch_id, []):
            level = record.screening_level
            counts[level] = counts.get(level, 0) + 1
        return counts

    def get_records(self, batch_id: str,
                    screening_level: Optional[ScreeningLevel] = None
                    ) -> List[TrialRecord]:
        """获取试验记录。"""
        records = self._trials.get(batch_id, [])
        if screening_level is not None:
            records = [r for r in records
                       if r.screening_level == screening_level.value]
        return list(records)

    def get_sharpes(self, batch_id: str) -> List[float]:
        """获取所有有 net_sharpe 的记录。"""
        return [r.net_sharpe for r in self._trials.get(batch_id, [])
                if r.net_sharpe is not None]

    def get_batch_ids(self) -> List[str]:
        return list(self._trials.keys())

    def summary(self) -> Dict:
        """汇总（供审计）。"""
        return {
            "n_batches": len(self._trials),
            "by_batch": {
                b: {
                    "n_counted": self.get_n(b),
                    "n_by_level": self.get_n_by_level(b),
                }
                for b in self._trials
            },
        }
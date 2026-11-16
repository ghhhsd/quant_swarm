"""因子记忆（v5.1：事件流投影）。

关键设计：
1. 因子记忆是事件流的投影，不是独立状态机。
2. 支持按状态/族/血统查询。
3. 支持从事件流重建。
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional

from core.event_log import EventLog, GLOBAL_EVENT_LOG


class FactorState(str, Enum):
    """因子状态。"""
    ACTIVE = "active"
    WATCH = "watch"
    DECAYING = "decaying"
    DOWNWEIGHT = "downweight"
    RETIRED = "retired"


@dataclass
class FactorStateRecord:
    """因子状态记录。"""
    fid: str
    state: FactorState
    family: str
    weight_multiplier: float = 1.0
    updated_at: float = 0.0


class FactorMemory:
    """因子记忆（事件流投影）。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._records: Dict[str, FactorStateRecord] = {}
        self.rebuild()

    def rebuild(self) -> None:
        """从事件流重建。"""
        self._records = {}
        # 1) 先应用 tree_node_added（建立因子基础信息）
        for event in self.event_log.query("tree_node_added"):
            p = event.payload
            fid = p["fid"]
            if fid not in self._records:
                self._records[fid] = FactorStateRecord(
                    fid=fid,
                    state=FactorState.ACTIVE,
                    family=p.get("family", "other"),
                    updated_at=event.timestamp,
                )
        # 2) 再应用 factor_state_transition（更新状态）
        for event in self.event_log.query("factor_state_transition"):
            p = event.payload
            fid = p["fid"]
            if fid not in self._records:
                continue
            self._records[fid].state = FactorState(p["to_state"])
            self._records[fid].updated_at = event.timestamp

    def get(self, fid: str) -> Optional[FactorStateRecord]:
        return self._records.get(fid)

    def get_by_state(self, state: FactorState) -> List[FactorStateRecord]:
        return [r for r in self._records.values() if r.state == state]

    def get_by_family(self, family: str) -> List[FactorStateRecord]:
        return [r for r in self._records.values() if r.family == family]

    def get_active_factors(self) -> List[str]:
        return [r.fid for r in self._records.values()
                if r.state != FactorState.RETIRED]

    def size(self) -> int:
        return len(self._records)
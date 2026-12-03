"""因子记忆（v5.1：事件流投影）。

关键设计：
1. 因子记忆是事件流的投影，不是独立状态机。
2. 支持按状态/族/血统查询。
3. 支持从事件流重建。
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG


class FactorState(str, Enum):
    """因子状态（唯一权威定义；l6 lifecycle 从此导入）。"""
    CANDIDATE = "candidate"
    SHADOW = "shadow"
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
    expression: str = ""
    weight_multiplier: float = 1.0
    updated_at: float = 0.0
    last_ablation: Dict = field(default_factory=dict)


class FactorMemory:
    """因子记忆（事件流投影）。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._records: Dict[str, FactorStateRecord] = {}
        self.rebuild()

    # 本投影消费的事件类型（顺序无关，仅作过滤集）
    _RELEVANT_EVENTS = frozenset({
        "tree_node_added", "factor_state_transition", "factor_weight_updated",
        "promoted", "shadow_started", "ablation_done", "shadow_ended",
    })

    def rebuild(self) -> None:
        """从事件流重建（按 append 的物理因果顺序回放，非按事件类型分组）。

        P0 修复：旧实现按 event_type 分组回放，导致 promoted 与
        factor_state_transition→retired 的先后取决于类型循环顺序，而非
        真实发生顺序。append-only 日志的物理顺序即因果顺序，直接顺序回放。
        """
        self._records = {}
        for event in self.event_log.get_events():
            if event.event_type in self._RELEVANT_EVENTS:
                self.apply_event(event)

    def _ensure_record(self, fid: str, event, family: str = "other"):
        record = self._records.get(fid)
        if record is None:
            record = FactorStateRecord(
                fid=fid, state=FactorState.CANDIDATE,
                family=family, updated_at=event.timestamp,
            )
            self._records[fid] = record
        return record

    def apply_event(self, event) -> None:
        """增量应用单个事件。

        构造时 rebuild() 全量回放；运行期新事件通过本方法增量投影，
        让 promoted / factor_state_transition / ablation_done 都反映到因子池。
        """
        p = event.payload
        etype = event.event_type
        fid = p.get("fid", p.get("hid", ""))
        if not fid:
            return

        if etype == "tree_node_added":
            record = self._ensure_record(fid, event, p.get("family", "other"))
            record.expression = p.get("expression", record.expression)
        elif etype == "factor_state_transition":
            record = self._ensure_record(fid, event)
            try:
                record.state = FactorState(p["to_state"])
            except ValueError:
                return
            # P0：降权/归零必须事件化，投影层才与生命周期记忆一致。
            if "weight_multiplier" in p:
                try:
                    record.weight_multiplier = float(p["weight_multiplier"])
                except (TypeError, ValueError):
                    pass
            record.updated_at = event.timestamp
        elif etype == "promoted":
            record = self._ensure_record(
                fid, event,
                (p.get("lineage", {}) or {}).get("family", "other"),
            )
            record.state = FactorState.ACTIVE
            record.expression = p.get("expression", record.expression)
            record.updated_at = event.timestamp
        elif etype == "shadow_started":
            record = self._ensure_record(fid, event)
            record.state = FactorState.SHADOW
            record.expression = p.get("expression", record.expression)
            record.updated_at = event.timestamp
        elif etype == "shadow_ended":
            record = self._ensure_record(fid, event)
            if p.get("decision") == "retracted":
                record.state = FactorState.CANDIDATE
            record.updated_at = event.timestamp
        elif etype == "factor_weight_updated":
            record = self._ensure_record(fid, event)
            try:
                record.weight_multiplier = float(p["weight_multiplier"])
            except (TypeError, ValueError):
                pass
            record.updated_at = event.timestamp
        elif etype == "ablation_done":
            result = p.get("result")
            if not isinstance(result, dict) or result.get("hid") not in (fid, None):
                return
            record = self._ensure_record(fid, event)
            record.last_ablation = result

    def get(self, fid: str) -> Optional[FactorStateRecord]:
        return self._records.get(fid)

    def get_by_state(self, state: FactorState) -> List[FactorStateRecord]:
        return [r for r in self._records.values() if r.state == state]

    def get_by_family(self, family: str) -> List[FactorStateRecord]:
        return [r for r in self._records.values() if r.family == family]

    def get_active_factors(self) -> List[str]:
        return [r.fid for r in self._records.values()
                if r.state != FactorState.RETIRED]

    def get_active_expressions(self) -> List[str]:
        """用于代理粗筛去重的真实表达式；fid 仅作兜底。"""
        return [
            r.expression or r.fid for r in self._records.values()
            if r.state != FactorState.RETIRED
        ]

    def size(self) -> int:
        return len(self._records)
"""v5.4 post_hoc 双层判定。

硬判定：同一叙事哈希或近邻叙事已被回测过 → post_hoc=True，不计生产 N。
软判定：同家族已有 admitted 且用户叙事时间更晚 → suspected_post_hoc=True，
单列报告但不自动拒绝。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import NEAR_DUPLICATE_NARRATIVE, SAME_FAMILY_ADMITTED_BEFORE_USER_NARRATIVE, SAME_NARRATIVE_HASH

def _tokens(text: str) -> set:
    return set(re.findall(r"[A-Za-z_]+|[\u4e00-\u9fff]+|\d+",
                          str(text).lower()))


def _jaccard(left: str, right: str) -> float:
    a, b = _tokens(left), _tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


@dataclass
class PostHocAssessment:
    post_hoc: bool
    suspected_post_hoc: bool
    cluster_id: str
    reasons: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "post_hoc": bool(self.post_hoc),
            "suspected_post_hoc": bool(self.suspected_post_hoc),
            "cluster_id": self.cluster_id,
            "reasons": list(self.reasons),
        }


class PostHocDetector:
    """从事件流判定叙事是否为事后解释。"""

    def __init__(self, event_log: Optional[EventLog] = None,
                 near_duplicate_threshold: float = 0.85):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.threshold = float(near_duplicate_threshold)

    def assess(self, record: Any) -> Dict[str, Any]:
        narrative_hash = str(getattr(record, "narrative_hash", ""))
        hid = str(getattr(record, "hid", ""))
        family = str(getattr(record, "family", "other"))
        provenance = getattr(record, "provenance", None)
        source = getattr(provenance, "source", None)
        source_value = getattr(source, "value", str(source or ""))
        ts = float(getattr(provenance, "ts", 0.0) or 0.0)
        text = str(getattr(getattr(record, "narrative", None),
                           "economic_logic", ""))

        reasons: List[str] = []
        cluster_id = narrative_hash[:16] or hid[:16]
        post_hoc = False
        suspected = False

        history = self._history_events()
        for event in history:
            payload = event.payload
            event_hash = str(payload.get("narrative_hash", ""))
            event_hid = str(payload.get("hid", ""))
            if event_hid and event_hid == hid:
                continue
            if not event_hash:
                continue
            if event_hash == narrative_hash:
                post_hoc = True
                cluster_id = str(payload.get("cluster_id") or event_hash[:16])
                reasons.append(SAME_NARRATIVE_HASH)
                break
            other_text = self._event_text(payload)
            if other_text and _jaccard(text, other_text) >= self.threshold:
                post_hoc = True
                cluster_id = str(payload.get("cluster_id") or event_hash[:16])
                reasons.append(NEAR_DUPLICATE_NARRATIVE)
                break

        if not post_hoc and source_value == "user_directed":
            for event in self.event_log.query("promoted"):
                payload = event.payload
                if str(payload.get("family", "")) != family:
                    continue
                if ts > 0 and event.timestamp < ts:
                    suspected = True
                    reasons.append(SAME_FAMILY_ADMITTED_BEFORE_USER_NARRATIVE)
                    break

        return PostHocAssessment(
            post_hoc=post_hoc, suspected_post_hoc=suspected,
            cluster_id=cluster_id, reasons=reasons,
        ).to_dict()

    def _history_events(self) -> List:
        events: List = []
        # 只有"已经用统计结果筛过"的叙事才构成事后解释基准；
        # narrative_proposed 只是意图，不能把同批近邻叙事互相判成 post_hoc。
        for event_type in ("backtested", "gate_decision"):
            events.extend(self.event_log.query(event_type))
        return events

    @staticmethod
    def _event_text(payload: Dict[str, Any]) -> str:
        narrative = payload.get("narrative")
        if isinstance(narrative, dict):
            return str(narrative.get("economic_logic", ""))
        return str(payload.get("economic_logic", ""))

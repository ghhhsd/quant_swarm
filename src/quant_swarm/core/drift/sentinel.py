"""v5.4 DriftSentinel：检测用户叙事与自主探索的比例/结构漂移。"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core import events as flow_events


DEFAULT_DRIFT_THRESHOLDS = {
    "max_user_share": 0.40,
    "min_entropy_ratio": 0.50,
    "min_approval_rate": 0.20,
    "min_proposals_for_rate": 3,
    "max_variant_share": 0.50,
}


@dataclass
class DriftMetrics:
    user_share: float
    family_entropy: float
    max_entropy: float
    proposal_approval_rate: float
    variant_explosion_rate: float
    n_accepted: int
    reasons: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_share": self.user_share,
            "family_entropy": self.family_entropy,
            "max_entropy": self.max_entropy,
            "proposal_approval_rate": self.proposal_approval_rate,
            "variant_explosion_rate": self.variant_explosion_rate,
            "n_accepted": self.n_accepted,
            "reasons": list(self.reasons),
        }


class DriftSentinel:
    """从事件流计算漂移指标；超阈值时写 drift_alert。"""

    def __init__(self, event_log: Optional[EventLog] = None,
                 thresholds: Optional[Dict[str, float]] = None,
                 n_families: int = 9):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.thresholds = dict(DEFAULT_DRIFT_THRESHOLDS)
        if thresholds:
            self.thresholds.update(thresholds)
        self.n_families = max(1, int(n_families))

    def evaluate(self) -> DriftMetrics:
        accepted = self.event_log.query(
            flow_events.NARRATIVE_INTAKE_ACCEPTED)
        n_accepted = len(accepted)

        source_counts: Dict[str, int] = {}
        family_counts: Dict[str, int] = {}
        cluster_counts: Dict[str, int] = {}
        for event in accepted:
            payload = event.payload
            source = payload.get("provenance", {}).get(
                "source", payload.get("source", "agent_autonomous"))
            source_counts[str(source)] = source_counts.get(str(source), 0) + 1
            family = str(payload.get("family", "other"))
            family_counts[family] = family_counts.get(family, 0) + 1
            cluster = str(payload.get("cluster_id") or family)
            cluster_counts[cluster] = cluster_counts.get(cluster, 0) + 1

        user_share = (source_counts.get("user_directed", 0) / n_accepted
                      if n_accepted else 0.0)
        max_entropy = math.log(self.n_families)
        family_entropy = self._entropy(family_counts)
        variant_share = (max(cluster_counts.values()) / n_accepted
                         if n_accepted else 0.0)

        proposals = self.event_log.query(flow_events.FAMILY_PROPOSAL)
        approvals = [
            e for e in self.event_log.query(
                flow_events.FAMILY_PROPOSAL_DECIDED)
            if e.payload.get("decision") == "approved"
        ]
        approval_rate = (len(approvals) / len(proposals) if proposals else 1.0)

        reasons: List[str] = []
        if user_share > self.thresholds["max_user_share"]:
            reasons.append(flow_events.USER_SHARE_TOO_HIGH)
        if (max_entropy > 0
                and family_entropy < max_entropy
                * self.thresholds["min_entropy_ratio"]):
            reasons.append(flow_events.FAMILY_COLLAPSE)
        if (len(proposals) >= self.thresholds["min_proposals_for_rate"]
                and approval_rate < self.thresholds["min_approval_rate"]):
            reasons.append(flow_events.PROPOSAL_PIPELINE_STALLED)
        if variant_share > self.thresholds["max_variant_share"]:
            reasons.append(flow_events.NARROW_DIRECTION_VARIANT_EXPLOSION)

        metrics = DriftMetrics(
            user_share=user_share,
            family_entropy=family_entropy,
            max_entropy=max_entropy,
            proposal_approval_rate=approval_rate,
            variant_explosion_rate=variant_share,
            n_accepted=n_accepted,
            reasons=reasons,
        )
        if reasons:
            self.event_log.append(flow_events.DRIFT_ALERT, metrics.to_dict())
        return metrics

    @staticmethod
    def _entropy(counts: Dict[str, int]) -> float:
        total = sum(counts.values())
        if total <= 0:
            return 0.0
        value = 0.0
        for count in counts.values():
            p = count / total
            value -= p * math.log(p)
        return float(value)

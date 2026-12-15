"""v5.4 双入口叙事模式的数据结构。

设计约束：
- 用户叙事与自主叙事在入口层统一为 NarrativeRecord；
- provenance/mode 是必填字段，保证任何叙事都能重放与归因；
- post_hoc/suspected_post_hoc/cluster_id 在入口即确定，后续统计门直接消费，
  避免"先放行再补记账"。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional
import hashlib
import json
import time


class NarrativeSource(str, Enum):
    """叙事来源（只影响配额与记账，不影响闸门）。"""

    USER_DIRECTED = "user_directed"
    AGENT_AUTONOMOUS = "agent_autonomous"
    EPSILON_EXPLORE = "epsilon_explore"

    @classmethod
    def parse(cls, value: Any) -> "NarrativeSource":
        if isinstance(value, cls):
            return value
        return cls(str(value))


class NarrativeMode(str, Enum):
    """叙事模式。acceptance 仅用于链路验收，不进入生产 N。"""

    PRODUCTION = "production"
    ACCEPTANCE = "acceptance"

    @classmethod
    def parse(cls, value: Any) -> "NarrativeMode":
        if isinstance(value, cls):
            return value
        return cls(str(value))


def _canonical_hash(payload: Dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False,
                   default=str).encode("utf-8")
    ).hexdigest()


@dataclass(frozen=True)
class Provenance:
    """叙事来源凭据（append-only 事件可重放的最小集合）。"""

    source: NarrativeSource
    author: str
    ts: float
    mode: NarrativeMode = NarrativeMode.PRODUCTION
    parent_hash: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source.value,
            "author": self.author,
            "ts": self.ts,
            "mode": self.mode.value,
            "parent_hash": self.parent_hash,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "Provenance":
        return cls(
            source=NarrativeSource.parse(payload.get("source",
                                                    NarrativeSource.AGENT_AUTONOMOUS.value)),
            author=str(payload.get("author", "unknown")),
            ts=float(payload.get("ts", time.time())),
            mode=NarrativeMode.parse(payload.get("mode",
                                                NarrativeMode.PRODUCTION.value)),
            parent_hash=str(payload.get("parent_hash", "")),
            metadata=dict(payload.get("metadata") or {}),
        )


@dataclass
class NarrativeRecord:
    """统一叙事记录：入口之后的唯一叙事载体。"""

    narrative: Any
    commitment: Any
    narrative_hash: str
    provenance: Provenance
    family: str
    post_hoc: bool = False
    suspected_post_hoc: bool = False
    duplicate_of: str = ""
    cluster_id: str = ""
    blocked: bool = False
    rejection_reason: str = ""

    def __post_init__(self) -> None:
        if not self.narrative_hash:
            n_hash = getattr(self.narrative, "content_hash", None)
            self.narrative_hash = n_hash() if callable(n_hash) else _canonical_hash(
                {"narrative": str(self.narrative)})
        if not self.cluster_id:
            self.cluster_id = self.narrative_hash[:16]

    @property
    def hid(self) -> str:
        return str(getattr(self.narrative, "hid", self.narrative_hash[:16]))

    def to_dict(self) -> Dict[str, Any]:
        narrative_dict = (self.narrative.to_dict()
                          if hasattr(self.narrative, "to_dict")
                          else {"text": str(self.narrative)})
        return {
            "hid": self.hid,
            "narrative": narrative_dict,
            "narrative_hash": self.narrative_hash,
            "commitment_hash": getattr(self.commitment, "hash", self.narrative_hash),
            "family": self.family,
            "provenance": self.provenance.to_dict(),
            "post_hoc": bool(self.post_hoc),
            "suspected_post_hoc": bool(self.suspected_post_hoc),
            "duplicate_of": self.duplicate_of,
            "cluster_id": self.cluster_id,
            "blocked": bool(self.blocked),
            "rejection_reason": self.rejection_reason,
        }


@dataclass(frozen=True)
class PolicyInputsSnapshot:
    """阶段 1 的政策输入快照（冻结后只追加事件，不回改）。"""

    family_counts: Dict[str, int]
    regime: str
    capacity_status: Dict[str, str]
    recent_decay_signals: tuple
    total_budget: int
    round_idx: int = 1
    batch_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "family_counts": dict(self.family_counts),
            "regime": self.regime,
            "capacity_status": dict(self.capacity_status),
            "recent_decay_signals": list(self.recent_decay_signals),
            "total_budget": int(self.total_budget),
            "round_idx": int(self.round_idx),
            "batch_id": self.batch_id,
        }

    def content_hash(self) -> str:
        return _canonical_hash(self.to_dict())


@dataclass(frozen=True)
class BudgetAllocation:
    """三条通道预算拆分结果。"""

    total_budget: int
    allocations: Dict[str, int]
    limits: Dict[str, float]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_budget": int(self.total_budget),
            "allocations": dict(self.allocations),
            "limits": dict(self.limits),
        }

    def content_hash(self) -> str:
        return _canonical_hash(self.to_dict())

    def cap_for(self, source: NarrativeSource) -> int:
        return int(self.allocations.get(source.value, 0))

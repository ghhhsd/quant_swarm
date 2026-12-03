"""v5.4 TaxonomyRegistry：人工签字冻结的家族分类表。

设计纪律：
- 家族分类不是从用户叙事中归纳出来的，否则用户想不到的家族永远不存在；
- 用户/Agent 叙事只能映射到已冻结家族；
- 未知家族写 family_proposal，批准后才升级 taxonomy hash。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple
import hashlib
import json
import time

from quant_swarm.core.config import FamilyDefinition, FamilyRegistry
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core import events as flow_events


@dataclass(frozen=True)
class TaxonomyVersion:
    """冻结的 taxonomy 版本。"""

    version: int
    families: Tuple[Tuple[str, int], ...]
    adr_ref: str
    approved_by: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": int(self.version),
            "families": [[name, quota] for name, quota in self.families],
            "adr_ref": self.adr_ref,
            "approved_by": self.approved_by,
        }

    def content_hash(self) -> str:
        return hashlib.sha256(
            json.dumps(self.to_dict(), sort_keys=True,
                       ensure_ascii=False).encode("utf-8")
        ).hexdigest()


class TaxonomyRegistry:
    """冻结家族表 + 家族提案流。"""

    def __init__(self, event_log: Optional[EventLog] = None,
                 family_registry: Optional[FamilyRegistry] = None,
                 adr_ref: str = "legacy-v3.8",
                 approved_by: str = "system"):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._family_registry = family_registry or FamilyRegistry(
            event_log=self.event_log)
        self._families: Dict[str, FamilyDefinition] = dict(
            self._family_registry._families)
        self._version = TaxonomyVersion(
            version=1,
            families=tuple(sorted(
                (name, fam.quota) for name, fam in self._families.items())),
            adr_ref=adr_ref,
            approved_by=approved_by,
        )
        self.event_log.append(flow_events.TAXONOMY_VERSION_COMMITTED, {
            **self._version.to_dict(),
            "taxonomy_hash": self._version.content_hash(),
            "committed_at": time.time(),
        })

    @property
    def version(self) -> int:
        return self._version.version

    @property
    def taxonomy_hash(self) -> str:
        return self._version.content_hash()

    def resolve(self, family: str, narrative_hash: str = "",
                author: str = "unknown") -> Tuple[str, str]:
        """把叙事家族映射到冻结分类；未知家族返回 other + 提案状态。"""
        name = str(family or "").strip().lower()
        if name in self._families:
            return name, "accepted"
        if name in ("", "other"):
            return "other", "other_fallback"
        proposal_hash = hashlib.sha256(
            f"{name}|{narrative_hash}|{author}".encode("utf-8")
        ).hexdigest()
        self.event_log.append(flow_events.FAMILY_PROPOSAL, {
            "family_name": name,
            "proposal_hash": proposal_hash,
            "narrative_hash": narrative_hash,
            "author": author,
            "status": "pending",
            "proposed_at": time.time(),
        })
        return "other", "proposal_pending"

    def approve_proposal(self, family: str, approved_by: str,
                         adr_ref: str, quota: int = 1) -> TaxonomyVersion:
        """人工批准后升级 taxonomy 版本。"""
        name = str(family or "").strip().lower()
        if not name:
            raise ValueError("family 不能为空")
        self.event_log.append(flow_events.FAMILY_PROPOSAL_DECIDED, {
            "family_name": name,
            "decision": "approved",
            "approved_by": approved_by,
            "adr_ref": adr_ref,
            "decided_at": time.time(),
        })
        if name not in self._families:
            self._families[name] = FamilyDefinition(
                family_name=name, quota=max(1, int(quota)),
                description=f"v5.4 proposal approved by {approved_by}",
            )
        next_version = self._version.version + 1
        self._version = TaxonomyVersion(
            version=next_version,
            families=tuple(sorted(
                (name, fam.quota) for name, fam in self._families.items())),
            adr_ref=adr_ref,
            approved_by=approved_by,
        )
        self.event_log.append(flow_events.TAXONOMY_VERSION_COMMITTED, {
            **self._version.to_dict(),
            "taxonomy_hash": self.taxonomy_hash,
            "committed_at": time.time(),
        })
        return self._version

    def reject_proposal(self, family: str, approved_by: str,
                        reason: str) -> None:
        self.event_log.append(flow_events.FAMILY_PROPOSAL_DECIDED, {
            "family_name": str(family or "").strip().lower(),
            "decision": "rejected",
            "approved_by": approved_by,
            "reason": reason,
            "decided_at": time.time(),
        })

    def families(self) -> Dict[str, int]:
        return {name: fam.quota for name, fam in self._families.items()}

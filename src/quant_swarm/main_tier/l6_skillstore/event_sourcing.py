"""
事件溯源投影。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Any, Optional

from quant_swarm.main_tier.l6_skillstore.state_machine import SkillState
from quant_swarm.core.event_log import Event, SqliteEventLog


@dataclass
class SkillProjection:
    fid: str
    code: str
    content_hash: str
    state: SkillState
    gate_params: Dict[str, Any]
    llm_calls_hash: str
    created_at: float
    history: List[Dict[str, Any]] = field(default_factory=list)


class SkillProjector:
    """技能投影器。"""

    def __init__(self, event_log: SqliteEventLog):
        self.event_log = event_log
        self.projection: Dict[str, SkillProjection] = {}

    def rebuild(self) -> Dict[str, SkillProjection]:
        self.projection = {}
        for event in self.event_log.events:
            self.apply_event(event)
        return self.projection

    def apply_event(self, event: Event) -> None:
        et = event.event_type
        p = event.payload

        if et == "skill_draft":
            fid = p["fid"]
            self.projection[fid] = SkillProjection(
                fid=fid,
                code=p["code"],
                content_hash=p["content_hash"],
                state=SkillState.DRAFT,
                gate_params=p.get("gate_params", {}),
                llm_calls_hash=p.get("llm_calls_hash", ""),
                created_at=event.timestamp,
            )
            self.projection[fid].history.append(
                {"event": et, "ts": event.timestamp})

        elif et in ("skill_accepted", "skill_committed", "skill_rejected"):
            fid = p["fid"]
            if fid not in self.projection:
                return
            state_map = {
                "skill_accepted": SkillState.ACCEPTED,
                "skill_committed": SkillState.COMMITTED,
                "skill_rejected": SkillState.REJECTED,
            }
            self.projection[fid].state = state_map[et]
            self.projection[fid].history.append(
                {"event": et, "ts": event.timestamp})

    def get(self, fid: str) -> Optional[SkillProjection]:
        return self.projection.get(fid)

    def get_by_state(self, state: SkillState) -> List[SkillProjection]:
        return [p for p in self.projection.values() if p.state == state]

    def size(self) -> int:
        return len(self.projection)

    def verify_consistency(self) -> List[str]:
        errors = []
        reference = SkillProjector(self.event_log)
        reference.rebuild()
        if set(self.projection.keys()) != set(reference.projection.keys()):
            errors.append("投影 fid 集合不一致")
            return errors
        for fid in self.projection:
            a = self.projection[fid]
            b = reference.projection[fid]
            if a.state != b.state:
                errors.append(f"{fid} 状态不一致: {a.state} vs {b.state}")
            if a.content_hash != b.content_hash:
                errors.append(f"{fid} 内容哈希不一致")
        return errors
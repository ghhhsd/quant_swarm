"""
技能库（投影视图）。
"""
from typing import List, Optional, Dict, Any

from quant_swarm.main_tier.l6_skillstore.state_machine import (
    SkillState, SkillStateMachine, StateTransition,
)
from quant_swarm.main_tier.l6_skillstore.event_sourcing import (
    SkillProjector, SkillProjection,
)
from quant_swarm.main_tier.l6_skillstore.content_hash import compute_skill_hash, llm_calls_hash
from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import SKILL_ACCEPTED, SKILL_COMMITTED, SKILL_DRAFT, SKILL_REJECTED

class SkillStore:
    """技能库（投影视图 + 状态机）。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        # P0：状态机与投影都从同一事件流按同一顺序重建，重启后不分叉。
        self.state_machine = SkillStateMachine()
        self.state_machine.rebuild(self.event_log)
        self.projector = SkillProjector(self.event_log)
        self.projector.rebuild()

    def draft(self, fid: str, code: str, gate_params: Dict[str, Any],
              llm_calls: List[LLMCallRecord]) -> SkillProjection:
        ch = compute_skill_hash(code, gate_params, llm_calls)
        lh = llm_calls_hash(llm_calls)
        ev = self.event_log.append(SKILL_DRAFT, {
            "fid": fid,
            "code": code,
            "content_hash": ch,
            "gate_params": gate_params,
            "llm_calls_hash": lh,
            "llm_calls_count": len(llm_calls),
        })
        self.projector.apply_event(ev)
        return self.projector.get(fid)

    def accept(self, fid: str, reason: str = "") -> StateTransition:
        t = self.state_machine.transition(fid, SkillState.ACCEPTED, reason)
        ev = self.event_log.append(SKILL_ACCEPTED, {
            "fid": fid, "reason": reason,
            "idempotency_key": t.idempotency_key,
        })
        self.projector.apply_event(ev)
        return t

    def commit(self, fid: str, reason: str = "") -> StateTransition:
        t = self.state_machine.transition(fid, SkillState.COMMITTED, reason)
        ev = self.event_log.append(SKILL_COMMITTED, {
            "fid": fid, "reason": reason,
            "idempotency_key": t.idempotency_key,
        })
        self.projector.apply_event(ev)
        return t

    def reject(self, fid: str, reason: str = "") -> StateTransition:
        t = self.state_machine.transition(fid, SkillState.REJECTED, reason)
        ev = self.event_log.append(SKILL_REJECTED, {
            "fid": fid, "reason": reason,
            "idempotency_key": t.idempotency_key,
        })
        self.projector.apply_event(ev)
        return t

    def get(self, fid: str) -> Optional[SkillProjection]:
        return self.projector.get(fid)

    def get_committed(self) -> List[SkillProjection]:
        return self.projector.get_by_state(SkillState.COMMITTED)

    def get_accepted(self) -> List[SkillProjection]:
        return self.projector.get_by_state(SkillState.ACCEPTED)

    def size(self) -> int:
        return self.projector.size()

    def verify_consistency(self) -> List[str]:
        return self.projector.verify_consistency()
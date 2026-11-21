"""
技能写入状态机。
"""
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Dict
import hashlib


class SkillState(str, Enum):
    DRAFT = "draft"
    ACCEPTED = "accepted"
    COMMITTED = "committed"
    REJECTED = "rejected"


VALID_TRANSITIONS = {
    SkillState.DRAFT: {SkillState.ACCEPTED, SkillState.REJECTED},
    SkillState.ACCEPTED: {SkillState.COMMITTED, SkillState.REJECTED},
    SkillState.COMMITTED: set(),
    SkillState.REJECTED: set(),
}


@dataclass
class StateTransition:
    fid: str
    from_state: SkillState
    to_state: SkillState
    reason: str
    idempotency_key: str
    event_hash: str = ""


class SkillStateMachine:
    """技能状态机。"""

    def __init__(self):
        self.states: Dict[str, SkillState] = {}
        self.transitions: Dict[str, list] = {}

    def transition(self, fid: str, to_state: SkillState,
                   reason: str = "") -> StateTransition:
        from_state = self.states.get(fid, SkillState.DRAFT)
        if fid not in self.states:
            from_state = SkillState.DRAFT

        # 幂等重放先于合法性判定：同一目标状态 + 同一理由视为同一意图，
        # 即使当前状态已推进，也返回原转移，避免误判为非法自环。
        existing = self.transitions.get(fid, [])
        for t in existing:
            if t.to_state == to_state and t.reason == reason:
                return t

        idempotency_key = hashlib.sha256(
            f"{fid}|{from_state.value}|{to_state.value}|{reason}".encode()
        ).hexdigest()

        if to_state not in VALID_TRANSITIONS.get(from_state, set()):
            raise ValueError(
                f"非法状态转移: {fid} {from_state.value} → {to_state.value}"
            )

        transition = StateTransition(
            fid=fid,
            from_state=from_state,
            to_state=to_state,
            reason=reason,
            idempotency_key=idempotency_key,
        )
        self.states[fid] = to_state
        self.transitions.setdefault(fid, []).append(transition)
        return transition

    def get_state(self, fid: str) -> Optional[SkillState]:
        return self.states.get(fid)

    def get_history(self, fid: str) -> list:
        return list(self.transitions.get(fid, []))
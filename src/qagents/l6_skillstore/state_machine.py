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

    # ------------------------------------------------------------------
    # 事件重建（P0：消除"投影是事实源、状态机持有第二份状态"的分叉）
    # ------------------------------------------------------------------
    # 事件 → 目标状态
    EVENT_TO_STATE = {
        "skill_accepted": SkillState.ACCEPTED,
        "skill_committed": SkillState.COMMITTED,
        "skill_rejected": SkillState.REJECTED,
    }

    def apply_event(self, event) -> None:
        """按事件增量推进状态机（不校验当前状态合法性，因为事件流即事实）。"""
        et = event.event_type
        p = event.payload
        if et == "skill_draft":
            fid = p["fid"]
            self.states.setdefault(fid, SkillState.DRAFT)
            return
        target = self.EVENT_TO_STATE.get(et)
        if target is None:
            return
        fid = p["fid"]
        reason = p.get("reason", "")
        # 幂等：同一目标状态 + 理由已存在则跳过（与 transition 的语义一致）
        for t in self.transitions.get(fid, []):
            if t.to_state == target and t.reason == reason:
                return
        from_state = self.states.get(fid, SkillState.DRAFT)
        self.states[fid] = target
        self.transitions.setdefault(fid, []).append(StateTransition(
            fid=fid,
            from_state=from_state,
            to_state=target,
            reason=reason,
            idempotency_key=p.get(
                "idempotency_key",
                hashlib.sha256(
                    f"{fid}|{from_state.value}|{target.value}|{reason}".encode()
                ).hexdigest(),
            ),
            event_hash=getattr(event, "content_hash", "") or "",
        ))

    def rebuild(self, event_log) -> None:
        """从事件流按 append 顺序重建状态机。"""
        self.states = {}
        self.transitions = {}
        for event in event_log.get_events():
            if event.event_type in ("skill_draft",) or event.event_type in self.EVENT_TO_STATE:
                self.apply_event(event)
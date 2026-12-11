"""Session 投影（v5.1：从事件流重建）。"""
from typing import Dict, Optional

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core.session.schema import Session, SessionState


class SessionProjection:
    """Session 投影。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._sessions: Dict[str, Session] = {}

    def rebuild(self) -> None:
        for event in self.event_log.query("session_created"):
            p = event.payload
            session = Session(
                session_id=p["session_id"],
                user_id=p["user_id"],
                purpose=p["purpose"],
                state=SessionState.ACTIVE,
                created_at=event.timestamp,
            )
            self._sessions[session.session_id] = session
        # 关闭与恢复语义对齐 SessionManager.apply_event（v5.8 P0 补）：
        # 此前只认 closed，不认 resumed，导致"关闭→恢复"在双投影间状态分叉。
        for event in self.event_log.query("session_closed"):
            sid = event.payload["session_id"]
            if sid in self._sessions:
                self._sessions[sid].state = SessionState.CLOSED
        for event in self.event_log.query("session_resumed"):
            sid = event.payload.get("session_id")
            if sid in self._sessions:
                self._sessions[sid].state = SessionState.ACTIVE

    def get(self, session_id: str) -> Optional[Session]:
        return self._sessions.get(session_id)
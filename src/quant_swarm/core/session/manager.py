"""Session 管理器（v5.1：三层记忆 + Context Window）。

关键设计：
1. Session 隔离（session_id 命名空间）
2. 三层记忆（工作/会话/长期）
3. Context Window 预算管理（超限触发摘要）
4. 记忆注入钩子（按 Agent 角色分层加载）
"""
from dataclasses import dataclass
from typing import Dict, List, Optional

from core.session.schema import Session, MemoryContext, SessionState
from core.event_log import EventLog, GLOBAL_EVENT_LOG


class SessionManager:
    """Session 管理器。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._sessions: Dict[str, Session] = {}
        # session_id → agent_role → working memory
        self._working_memory: Dict[str, Dict[str, List[Dict]]] = {}
        # session_id → session memory
        self._session_memory: Dict[str, List[Dict]] = {}
        # session_id → long term memory (learnings)
        self._long_term_memory: Dict[str, List[Dict]] = {}

    def create_session(self, user_id: str, purpose: str) -> Session:
        session = Session.create(user_id, purpose)
        self._sessions[session.session_id] = session
        self._working_memory[session.session_id] = {}
        self._session_memory[session.session_id] = []
        self._long_term_memory[session.session_id] = []
        self.event_log.append("session_created", {
            "session_id": session.session_id,
            "user_id": user_id,
            "purpose": purpose,
        })
        return session

    def get_memory_for_agent(self, session_id: str,
                             agent_role: str) -> MemoryContext:
        """按 Agent 角色返回不同粒度的记忆。"""
        working = self._working_memory.get(session_id, {}).get(agent_role, [])
        # 辩手：最近 3 轮分歧摘要
        if agent_role in ("debate_bull", "debate_bear"):
            session = self._session_memory.get(session_id, [])[-3:]
            long_term = []
        # 编码员：市场状态 + 最近 5 条 Learnings
        elif agent_role == "codegen":
            session = self._session_memory.get(session_id, [])
            long_term = self._long_term_memory.get(session_id, [])[-5:]
        # 分析师：市场状态
        else:
            session = self._session_memory.get(session_id, [])[:1]
            long_term = []

        # 估算 Token 数
        est = sum(len(str(m)) for m in working + session + long_term) // 4
        return MemoryContext(
            agent_role=agent_role,
            working_memory=working[-10:],
            session_memory=session,
            long_term_memory=long_term,
            estimated_tokens=est,
        )

    def inject_memory(self, session_id: str, agent_role: str,
                      messages: List[Dict],
                      max_tokens: int = 8000) -> List[Dict]:
        """记忆注入钩子：若超预算，触发摘要。"""
        ctx = self.get_memory_for_agent(session_id, agent_role)
        if ctx.estimated_tokens > max_tokens:
            # 超预算：只注入工作记忆
            memory_text = "\n".join(
                str(m) for m in ctx.working_memory[-3:])
        else:
            memory_text = "\n".join(
                str(m) for m in ctx.working_memory + ctx.session_memory
                + ctx.long_term_memory)
        if not memory_text:
            return messages
        return [{"role": "system", "content": f"记忆上下文:\n{memory_text}"}] + messages

    def append_working_memory(self, session_id: str, agent_role: str,
                              item: Dict) -> None:
        self._working_memory.setdefault(session_id, {}) \
            .setdefault(agent_role, []).append(item)

    def append_session_memory(self, session_id: str, item: Dict) -> None:
        self._session_memory.setdefault(session_id, []).append(item)

    def append_long_term_memory(self, session_id: str, item: Dict) -> None:
        self._long_term_memory.setdefault(session_id, []).append(item)

    def close_session(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is None:
            return
        session.state = SessionState.CLOSED
        self.event_log.append("session_closed", {"session_id": session_id})
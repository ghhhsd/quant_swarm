"""Session 数据结构（v5.1）。"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional
import time
import uuid


class SessionState(str, Enum):
    """Session 状态。"""
    ACTIVE = "active"
    SUSPENDED = "suspended"
    CLOSED = "closed"


@dataclass
class Session:
    """Session。"""
    session_id: str
    user_id: str
    purpose: str
    state: SessionState
    created_at: float
    max_context_tokens: int = 128000
    current_context_tokens: int = 0

    @staticmethod
    def create(user_id: str, purpose: str,
               max_context_tokens: int = 128000) -> "Session":
        return Session(
            session_id=f"sess_{uuid.uuid4().hex[:12]}",
            user_id=user_id,
            purpose=purpose,
            state=SessionState.ACTIVE,
            created_at=time.time(),
            max_context_tokens=max_context_tokens,
        )


@dataclass
class MemoryContext:
    """记忆上下文（按 Agent 角色分层返回）。"""
    agent_role: str
    working_memory: List[Dict] = field(default_factory=list)
    session_memory: List[Dict] = field(default_factory=list)
    long_term_memory: List[Dict] = field(default_factory=list)
    estimated_tokens: int = 0
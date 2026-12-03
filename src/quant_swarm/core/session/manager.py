"""Session 管理器（v5.5：三层记忆 + Context Window + 事件投影）。

关键设计：
1. Session 隔离（session_id 命名空间）
2. 三层记忆（工作/会话/长期）——与 FactorMemory 同构的事件流投影
3. Context Window 预算管理（超限走显式压缩钩子，不静默截断）
4. 记忆注入钩子（按 Agent 角色分层加载）

v5.5 修正（增量3/4）：
- 旧实现只在内存 dictionary 里 append_*，没有生产写入者，也不从事件流重建——
  重启即丢，且 append_* 从未被 orchestrator 调用（README 自标"骨架实现"）。
- 现在所有 append_* 都写 memory_recorded 事件，并提供 apply_event() 增量投影 +
  rebuild() 从事件流恢复；last_seq 位点可抽样全量重放校验。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Any
import time

from quant_swarm.core.session.schema import Session, MemoryContext, SessionState
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import MEMORY_RECORDED, SESSION_CLOSED, SESSION_CREATED, SESSION_ID_MISMATCH, SESSION_RESUMED
# 记忆层标识（写入 memory_recorded 事件的 layer 字段）
LAYER_WORKING = "working"
LAYER_SESSION = "session"
LAYER_LONG_TERM = "long_term"


@dataclass
class ReplayState:
    """位点校验用的最小快照（按 session 计数）。"""
    session_ids: tuple = ()
    memory_counts: tuple = ()


class SessionManager:
    """Session 管理器（事件流投影 + 三层记忆）。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._sessions: Dict[str, Session] = {}
        # session_id → agent_role → working memory
        self._working_memory: Dict[str, Dict[str, List[Dict]]] = {}
        self._session_memory: Dict[str, List[Dict]] = {}
        self._long_term_memory: Dict[str, List[Dict]] = {}
        self._last_seq = 0
        self.rebuild()

    # ------------------------------------------------------------------
    # 事件投影（与 FactorMemory.rebuild + apply_event 同构）
    # ------------------------------------------------------------------
    def rebuild(self) -> None:
        """从事件流重建会话与三层记忆（按事件顺序回放）。"""
        self._sessions = {}
        self._working_memory = {}
        self._session_memory = {}
        self._long_term_memory = {}
        self._last_seq = 0
        for event in self.event_log.get_events():
            self.apply_event(event)
            self._last_seq += 1

    def apply_event(self, event) -> None:
        """增量投影单个事件（session_created/closed + memory_recorded）。"""
        p = event.payload
        etype = event.event_type
        if etype == "session_created":
            sid = p["session_id"]
            self._sessions[sid] = Session(
                session_id=sid, user_id=p.get("user_id", ""),
                purpose=p.get("purpose", ""), state=SessionState.ACTIVE,
                created_at=event.timestamp,
            )
            self._working_memory.setdefault(sid, {})
            self._session_memory.setdefault(sid, [])
            self._long_term_memory.setdefault(sid, [])
        elif etype == "session_closed":
            sid = p.get("session_id")
            if sid in self._sessions:
                self._sessions[sid].state = SessionState.CLOSED
        elif etype == "session_resumed":
            sid = p.get("session_id")
            if sid in self._sessions:
                self._sessions[sid].state = SessionState.ACTIVE
        elif etype == "memory_recorded":
            self._apply_memory_event(p)

    def _apply_memory_event(self, p: Dict[str, Any]) -> None:
        sid = p.get("session_id")
        if not sid:
            return
        layer = p.get("layer")
        item = dict(p.get("item") or {})
        if layer == LAYER_WORKING:
            role = p.get("agent_role", "unknown")
            self._working_memory.setdefault(sid, {}).setdefault(
                role, []).append(item)
        elif layer == LAYER_SESSION:
            self._session_memory.setdefault(sid, []).append(item)
        elif layer == LAYER_LONG_TERM:
            self._long_term_memory.setdefault(sid, []).append(item)

    # ------------------------------------------------------------------
    # 会话生命周期
    # ------------------------------------------------------------------
    def create_session(self, user_id: str, purpose: str) -> Session:
        session = Session.create(user_id, purpose)
        ev = self.event_log.append(SESSION_CREATED, {
            "session_id": session.session_id,
            "user_id": user_id,
            "purpose": purpose,
        })
        self.apply_event(ev)
        self._last_seq += 1
        return session

    def attach_session(self, session_id: str, user_id: str = "",
                       purpose: str = "") -> Session:
        """按显式 session_id 跨轮复用 Session（v5.8 P0）。

        与 create_session 的区别：id 由调用方给定并保持稳定，因此多轮研究
        共享同一份会话记忆投影；不存在时创建指定 id 的 Session。

        租户隔离：若已存在 Session 的 user_id 与请求不一致，写
        session_id_mismatch 事件后确定性拒绝，不允许跨用户串用记忆。
        """
        existing = self._sessions.get(session_id)
        if existing is not None:
            if (user_id and existing.user_id
                    and user_id != existing.user_id):
                self.event_log.append(SESSION_ID_MISMATCH, {
                    "session_id": session_id,
                    "requested_user_id": user_id,
                    "owner_user_id": existing.user_id,
                })
                raise ValueError(
                    f"session_id {session_id} 属于 {existing.user_id}，"
                    f"拒绝被 {user_id} 复用")
            ev = self.event_log.append(SESSION_RESUMED, {
                "session_id": session_id,
                "reason": "cross_round_reuse",
                "was_closed": existing.state == SessionState.CLOSED,
            })
            self.apply_event(ev)
            self._last_seq += 1
            return self._sessions[session_id]

        session = Session(
            session_id=session_id,
            user_id=user_id,
            purpose=purpose,
            state=SessionState.ACTIVE,
            created_at=time.time(),
        )
        ev = self.event_log.append(SESSION_CREATED, {
            "session_id": session.session_id,
            "user_id": user_id,
            "purpose": purpose,
            "explicit_id": True,
        })
        self.apply_event(ev)
        self._last_seq += 1
        return session

    def close_session(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is None or session.state == SessionState.CLOSED:
            return
        ev = self.event_log.append(SESSION_CLOSED, {
            "session_id": session_id})
        self.apply_event(ev)
        self._last_seq += 1

    # ------------------------------------------------------------------
    # 生产写入（全部先落事件，再增量投影）
    # ------------------------------------------------------------------
    def append_working_memory(self, session_id: str, agent_role: str,
                              item: Dict) -> None:
        ev = self.event_log.append(MEMORY_RECORDED, {
            "session_id": session_id, "layer": LAYER_WORKING,
            "agent_role": agent_role, "item": item,
        })
        self.apply_event(ev)
        self._last_seq += 1

    def append_session_memory(self, session_id: str, item: Dict) -> None:
        ev = self.event_log.append(MEMORY_RECORDED, {
            "session_id": session_id, "layer": LAYER_SESSION, "item": item,
        })
        self.apply_event(ev)
        self._last_seq += 1

    def append_long_term_memory(self, session_id: str, item: Dict) -> None:
        ev = self.event_log.append(MEMORY_RECORDED, {
            "session_id": session_id, "layer": LAYER_LONG_TERM, "item": item,
        })
        self.apply_event(ev)
        self._last_seq += 1

    # ------------------------------------------------------------------
    # 读取（按 Agent 角色分层）
    # ------------------------------------------------------------------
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
        # 分析师：v5.8 P0 起取最近 3 轮会话摘要——跨轮延续后必须让上一轮
        # 的研究语境可见；仅取首条会让"延续"退化成只读第一轮。
        else:
            session = self._session_memory.get(session_id, [])[-3:]
            long_term = []

        est = self.estimate_tokens(working + session + long_term)
        return MemoryContext(
            agent_role=agent_role,
            working_memory=working[-10:],
            session_memory=session,
            long_term_memory=long_term,
            estimated_tokens=est,
        )

    @staticmethod
    def estimate_tokens(items: List[Any]) -> int:
        """真实 token 计数（tiktoken 可用时），否则按 4 字符/token 估算。"""
        if not items:
            return 0
        text = "\n".join(str(m) for m in items)
        try:
            import tiktoken  # type: ignore
            enc = tiktoken.get_encoding("cl100k_base")
            return len(enc.encode(text))
        except Exception:
            return max(1, len(text) // 4)

    def inject_memory(self, session_id: str, agent_role: str,
                      messages: List[Dict],
                      max_tokens: int = 8000) -> List[Dict]:
        """记忆注入钩子：超预算不静默截断，只保留工作记忆并显式留痕。

        完整的可重算压缩走 ContextAssembler（增量2）。这里保留兼容签名，
        超预算时不再静默丢弃会话/长期记忆——写一条 context_compacted
        事件（含前后 hash），让删减可审计、可回放。
        """
        ctx = self.get_memory_for_agent(session_id, agent_role)
        if ctx.estimated_tokens > max_tokens:
            memory_text = "\n".join(str(m) for m in ctx.working_memory[-3:])
            from quant_swarm.core.context import ContextAssembler
            ContextAssembler.record_compaction(
                self.event_log, session_id=session_id, agent_role=agent_role,
                before_items=ctx.working_memory + ctx.session_memory
                + ctx.long_term_memory,
                after_items=ctx.working_memory[-3:],
                reason="token_budget_exceeded",
            )
        else:
            memory_text = "\n".join(
                str(m) for m in ctx.working_memory + ctx.session_memory
                + ctx.long_term_memory)
        if not memory_text:
            return messages
        return [{"role": "system", "content": f"记忆上下文:\n{memory_text}"}] + messages

    # ------------------------------------------------------------------
    # 位点校验（增量4）
    # ------------------------------------------------------------------
    def snapshot_state(self) -> ReplayState:
        counts = []
        for sid, roles in self._working_memory.items():
            for role, items in roles.items():
                counts.append((sid, role, len(items)))
        return ReplayState(
            session_ids=tuple(sorted(self._sessions)),
            memory_counts=tuple(sorted(counts)),
        )

    @property
    def last_seq(self) -> int:
        return self._last_seq

    # ------------------------------------------------------------------
    # 检查点序列化（v5.8 P1：增量投影的起点）
    # ------------------------------------------------------------------
    def export_state(self) -> Dict[str, Any]:
        """导出可 JSON 序列化的投影状态，供 EventLog 检查点使用。"""
        sessions: Dict[str, Any] = {}
        for sid, s in self._sessions.items():
            sessions[sid] = {
                "session_id": s.session_id,
                "user_id": s.user_id,
                "purpose": s.purpose,
                "state": s.state.value,
                "created_at": s.created_at,
                "max_context_tokens": s.max_context_tokens,
                "current_context_tokens": s.current_context_tokens,
            }
        return {
            "sessions": sessions,
            "working_memory": self._working_memory,
            "session_memory": self._session_memory,
            "long_term_memory": self._long_term_memory,
        }

    def restore_state(self, state: Dict[str, Any]) -> None:
        """从检查点恢复投影状态（恢复后由 EventLog 增量回放后续事件）。"""
        self._sessions = {}
        for sid, raw in (state.get("sessions") or {}).items():
            self._sessions[sid] = Session(
                session_id=raw["session_id"],
                user_id=raw.get("user_id", ""),
                purpose=raw.get("purpose", ""),
                state=SessionState(raw.get("state", SessionState.ACTIVE.value)),
                created_at=float(raw.get("created_at", 0.0)),
                max_context_tokens=int(raw.get(
                    "max_context_tokens", 128000)),
                current_context_tokens=int(raw.get(
                    "current_context_tokens", 0)),
            )
        self._working_memory = dict(state.get("working_memory") or {})
        self._session_memory = dict(state.get("session_memory") or {})
        self._long_term_memory = dict(state.get("long_term_memory") or {})

    def set_replay_position(self, last_seq: int) -> None:
        """由检查点恢复设置位点，后续与全量 rebuild 的位点校验口径一致。"""
        self._last_seq = int(last_seq)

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
import threading
import time

from quant_swarm.core.session.schema import Session, MemoryContext, SessionState
from quant_swarm.core.event_log import SqliteEventLog

from quant_swarm.core.events import MEMORY_RECORDED, SESSION_CLOSED, SESSION_CREATED, SESSION_ID_MISMATCH, SESSION_RESUMED, MEMORY_MISSING_ROLE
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

    def __init__(self, event_log: SqliteEventLog,
                 restore_from_checkpoint: Optional[str] = None,
                 replay_context=None):
        """``replay_context`` 可选（Q85 §5 第5步 C 类记忆）；None = 零行为变更。

        注入 ``core.effect.state_replay.StateWriteReplayContext``。三层记忆从事件流
        rebuild，命中时该事件已在投影里，故只抑制 append（不再 apply_event）。
        幂等键 =(session_id, layer, item_hash)——item 内容哈希覆盖 round_idx /
        proposal_id / 统计值，稳定且天然支持多轮多条，比仅 round_idx 更精确。
        """
        self.event_log = event_log
        self.replay_context = replay_context
        self._sessions: Dict[str, Session] = {}
        # session_id → agent_role → working memory
        self._working_memory: Dict[str, Dict[str, List[Dict]]] = {}
        self._session_memory: Dict[str, List[Dict]] = {}
        self._long_term_memory: Dict[str, List[Dict]] = {}
        self._last_seq = 0
        # v5.8 P0 补（P1-1）：投影更新 + 位点推进的临界区锁。此前
        # event_log.append 有锁、apply_event/_last_seq 在锁外，多线程共享
        # 一个 manager 时会投影/位点竞态。锁覆盖 apply_event 与 _last_seq 推进。
        self._lock = threading.Lock()
        if restore_from_checkpoint:
            # v5.8 P0 补（P0-4）：可选冷启动加速——从检查点恢复投影并只回放
            # 位点之后的事件。对账失败（版本/位点/链哈希任一不符）由
            # restore_checkpoint 写 checkpoint_rejected 后抛 CheckpointError，
            # 此处退化全量 rebuild（检查点只是可丢弃的加速结构）。
            self._restore_or_rebuild(restore_from_checkpoint)
        else:
            self.rebuild()

    def _restore_or_rebuild(self, name: str) -> None:
        """尝试从检查点恢复；任何失败退化全量 rebuild。"""
        try:
            self.event_log.restore_checkpoint(name, {"session": self})
        except Exception:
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
                max_context_tokens=int(p.get("max_context_tokens", 128000)),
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
            if not p.get("agent_role"):
                # v5.8 P0 补（P1-2）：working memory 漏带 agent_role 不再静默
                # 兜底进 unknown 桶——写一条告警事件，使"读不回的记忆"可定位。
                self.event_log.append(MEMORY_MISSING_ROLE, {
                    "session_id": sid, "layer": layer,
                    "item": item,
                }, scope=self._scope(sid, self._sessions.get(sid).user_id
                                     if sid in self._sessions else ""))
            self._working_memory.setdefault(sid, {}).setdefault(
                role, []).append(item)
        elif layer == LAYER_SESSION:
            self._session_memory.setdefault(sid, []).append(item)
        elif layer == LAYER_LONG_TERM:
            self._long_term_memory.setdefault(sid, []).append(item)

    # ------------------------------------------------------------------
    # 会话生命周期
    # ------------------------------------------------------------------
    def create_session(self, user_id: str, purpose: str,
                       tenant: str = "",
                       max_context_tokens: int = 128000) -> Session:
        session = Session.create(user_id, purpose,
                                 max_context_tokens=max_context_tokens)
        self._append_and_project(SESSION_CREATED, {
            "session_id": session.session_id,
            "user_id": user_id,
            "purpose": purpose,
            "tenant": tenant,
            "max_context_tokens": max_context_tokens,
        }, scope=self._scope(session.session_id, user_id, tenant))
        # 返回投影重建后的权威对象（apply_event 存入 _sessions 的实例），
        # 避免"create 返回对象"与"投影对象"分叉——二者此前是两个独立实例。
        return self._sessions[session.session_id]

    @staticmethod
    def _scope(session_id: str, user_id: str, tenant: str = "") -> Dict[str, Any]:
        """构造会话事件作用域（session_id/user_id/tenant，空 tenant 省略）。"""
        scope: Dict[str, Any] = {"session_id": session_id, "user_id": user_id}
        if tenant:
            scope["tenant"] = tenant
        return scope

    def _project(self, ev) -> None:
        """锁内投影单个事件并推进位点（P1-1：apply_event 与 _last_seq 同临界区）。"""
        with self._lock:
            self.apply_event(ev)
            self._last_seq += 1

    def _append_and_project(self, etype: str, payload: Dict[str, Any],
                            scope: Optional[Dict[str, Any]] = None) -> Any:
        """追加事件并投影，全程同一临界区（v6.25 批次 2 / A2）。

        此前写入路径是「event_log.append（EventLog 锁）→ _project（本 manager
        锁）」两段式，两把锁之间存在窗口：A 追加 ev1 后尚未投影时被抢占，B
        追加 ev2 并先投影，随后 A 才投影 ev1。对 append-only 列表无害，但会
        使状态迁移型投影（created/closed/resumed）顺序与事件流权威顺序不一致，
        并发下 rebuild() 后结果可能分叉。此处把「追加→投影→位点推进」合成
        一个原子序列，锁顺序恒为「本 manager 锁 → EventLog 锁」，无反向嵌套。
        """
        with self._lock:
            ev = self.event_log.append(etype, payload, scope=scope)
            self.apply_event(ev)
            self._last_seq += 1
            return ev

    def attach_session(self, session_id: str, user_id: str = "",
                       purpose: str = "", tenant: str = "",
                       max_context_tokens: int = 128000) -> Session:
        """按显式 session_id 跨轮复用 Session（v5.8 P0）。

        与 create_session 的区别：id 由调用方给定并保持稳定，因此多轮研究
        共享同一份会话记忆投影；不存在时创建指定 id 的 Session。

        租户隔离：若已存在 Session 的 user_id 与请求不一致，写
        session_id_mismatch 事件后确定性拒绝，不允许跨用户串用记忆。
        v5.8 P0 补强：请求 user_id 为空视为未声明归属，同样拒绝复用——
        禁止"双方为空直接放过"造成的跨租户串用。
        """
        existing = self._sessions.get(session_id)
        if existing is not None:
            # 请求方未声明 user_id（为空）或与既有 owner 不一致 → 确定性拒绝。
            if (not user_id) or (existing.user_id and user_id != existing.user_id):
                self.event_log.append(SESSION_ID_MISMATCH, {
                    "session_id": session_id,
                    "requested_user_id": user_id,
                    "owner_user_id": existing.user_id,
                }, scope=self._scope(session_id, user_id, tenant))
                raise ValueError(
                    f"session_id {session_id} 属于 {existing.user_id}，"
                    f"拒绝被 {user_id} 复用")
            ev = self._append_and_project(SESSION_RESUMED, {
                "session_id": session_id,
                "reason": "cross_round_reuse",
                "was_closed": existing.state == SessionState.CLOSED,
            }, scope=self._scope(session_id, user_id, tenant))
            return self._sessions[session_id]

        session = Session(
            session_id=session_id,
            user_id=user_id,
            purpose=purpose,
            state=SessionState.ACTIVE,
            created_at=time.time(),
            max_context_tokens=max_context_tokens,
        )
        self._append_and_project(SESSION_CREATED, {
            "session_id": session.session_id,
            "user_id": user_id,
            "purpose": purpose,
            "explicit_id": True,
            "tenant": tenant,
            "max_context_tokens": max_context_tokens,
        }, scope=self._scope(session_id, user_id, tenant))
        return self._sessions[session_id]

    def close_session(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is None or session.state == SessionState.CLOSED:
            return
        self._append_and_project(SESSION_CLOSED, {
            "session_id": session_id},
            scope=self._scope(session_id, session.user_id))

    # ------------------------------------------------------------------
    # 生产写入（全部先落事件，再增量投影）
    # ------------------------------------------------------------------
    def _memory_gate(self, session_id: str, layer: str, item: Dict,
                     role: str = ""):
        """C 类记忆写口前置判定（MEMORY_OP，键=稳定身份字段，非内容哈希）。

        **两处 e2e 纠偏**：
        1. 不用整个 item 内容哈希——L7 item 含 n_promoted/n_coded 统计值，
           恢复读回不记账时值会变 → 键变 → 永不命中；
        2. **session_id 不进幂等键**——chain-B 恢复时每轮新建随机 session_id
           （orchestrator L0 未复用原 session），含它则恢复必不命中（e2e 实测
           memory_recorded 3→6）。设计稿 §3.4 的 (session_id, round_idx, role)
           假设 session_id 稳定，与实码不符。改以 run 级稳定身份
           (layer, round_idx, role, proposal_id, skill) 为键——run_id 已由
           StateWriteReplayContext 强制进 scope，per-run 隔离不依赖 session_id。
        off → None。
        """
        if self.replay_context is None:
            return None
        from quant_swarm.core.effect.state_replay import (
            MEMORY_OP, begin_state_write,
        )
        return begin_state_write(
            self.replay_context, self.event_log,
            op=MEMORY_OP, scope={},
            params={
                "layer": layer,
                "round_idx": item.get("round_idx", ""),
                "proposal_id": item.get("proposal_id", ""),
                "skill": item.get("skill", ""),
                "role": role,
            },
        )

    def _append_memory(self, etype: str, payload: Dict, scope: Dict,
                       gate) -> None:
        """按 gate 追加记忆事件：命中跳过 append + apply（投影已 rebuild 含此条）；
        未命中把 ``_effect`` 原子并入同一次 append；off 走原路径。锁内原子不变。"""
        with self._lock:
            if gate is not None and not gate.should_execute:
                return
            if gate is not None and gate.meta is not None:
                from quant_swarm.core.effect.event_meta import attach_effect
                payload = attach_effect(payload, gate.meta.to_payload())
                scope = {**scope, **gate.meta.scope}
                ev = self.event_log.append(etype, payload, scope=scope)
            else:
                ev = self.event_log.append(etype, payload, scope=scope)
            self.apply_event(ev)
            self._last_seq += 1

    def append_working_memory(self, session_id: str, agent_role: str,
                              item: Dict) -> None:
        session = self._sessions.get(session_id)
        owner = session.user_id if session is not None else ""
        gate = self._memory_gate(session_id, LAYER_WORKING, item, role=agent_role)
        self._append_memory(MEMORY_RECORDED, {
            "session_id": session_id, "layer": LAYER_WORKING,
            "agent_role": agent_role, "item": item,
        }, self._scope(session_id, owner), gate)

    def append_session_memory(self, session_id: str, item: Dict) -> None:
        session = self._sessions.get(session_id)
        owner = session.user_id if session is not None else ""
        gate = self._memory_gate(session_id, LAYER_SESSION, item)
        self._append_memory(MEMORY_RECORDED, {
            "session_id": session_id, "layer": LAYER_SESSION, "item": item,
        }, self._scope(session_id, owner), gate)

    def append_long_term_memory(self, session_id: str, item: Dict) -> None:
        session = self._sessions.get(session_id)
        owner = session.user_id if session is not None else ""
        gate = self._memory_gate(session_id, LAYER_LONG_TERM, item)
        self._append_memory(MEMORY_RECORDED, {
            "session_id": session_id, "layer": LAYER_LONG_TERM, "item": item,
        }, self._scope(session_id, owner), gate)

    # ------------------------------------------------------------------
    # 读取（按 Agent 角色分层）
    # ------------------------------------------------------------------
    def get_memory_for_agent(self, session_id: str,
                             agent_role: str,
                             query: Optional[str] = None,
                             max_tokens: Optional[int] = None) -> MemoryContext:
        """按 Agent 角色返回不同粒度的记忆。

        v5.8 P0 补（P1-3）：固定尾部切片替换为「去重 + 可选关键词召回 +
        按 token 预算裁剪」，避免旧结论被无条件挤掉、重复摘要反复注入。
        query 非空时按关键词召回排序；max_tokens 非空时按优先级裁剪。
        """
        working_all = self._working_memory.get(session_id, {}).get(agent_role, [])
        # v5.8 P0 补（P0-5）：工作记忆是"本轮 scratch"，跨轮复用不应把上一轮
        # 的临时状态当"最新 10 条"读回。若条目带 round_idx，只取最新一轮的
        # 条目；否则退化为最近 10 条（兼容历史/测试无 round_idx 的写入）。
        working = self._latest_round_working(working_all)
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

        # 去重（按内容 hash，保序）
        session = self._dedup(session)
        long_term = self._dedup(long_term)
        working = self._dedup(working)

        # 关键词召回排序（query 非空时，命中的排前）
        if query:
            session = self._rank_by_query(session, query)
            long_term = self._rank_by_query(long_term, query)

        # token 预算裁剪：working 优先，其次 session，最后 long_term
        if max_tokens is not None:
            working, session, long_term = self._trim_by_budget(
                working, session, long_term, max_tokens)

        est = self.estimate_tokens(working + session + long_term)
        return MemoryContext(
            agent_role=agent_role,
            working_memory=working[-10:],
            session_memory=session,
            long_term_memory=long_term,
            estimated_tokens=est,
        )

    @staticmethod
    def _dedup(items: List[Dict]) -> List[Dict]:
        """按内容 hash 去重（保序）。"""
        seen = set()
        out = []
        for it in items:
            h = hash(str(sorted(it.items())) if isinstance(it, dict) else str(it))
            if h in seen:
                continue
            seen.add(h)
            out.append(it)
        return out

    @staticmethod
    def _rank_by_query(items: List[Dict], query: str) -> List[Dict]:
        """按 query 关键词命中数降序重排（命中多的在前，未命中的保持原相对序）。"""
        if not query:
            return items
        tokens = set(t for t in query.replace(",", " ").split() if t)
        if not tokens:
            return items
        def _score(it):
            text = str(it)
            return sum(1 for t in tokens if t in text)
        return sorted(items, key=_score, reverse=True)

    @staticmethod
    def _trim_by_budget(working: List[Dict], session: List[Dict],
                        long_term: List[Dict],
                        max_tokens: int) -> tuple:
        """按优先级裁剪到 token 预算：working → session → long_term。"""
        def _fit(keep):
            return SessionManager.estimate_tokens(keep) <= max_tokens

        keep = list(working)
        # working 优先整块保留；超预算则裁剪 working 尾部
        if not _fit(keep):
            keep = []
        # session 依次追加，超预算则停
        for it in session:
            if _fit(keep + [it]):
                keep.append(it)
        # long_term 最后追加
        for it in long_term:
            if _fit(keep + [it]):
                keep.append(it)
        # 重新拆分（按对象身份归属回各层）
        new_working = [i for i in working if i in keep]
        new_session = [i for i in session if i in keep]
        new_long = [i for i in long_term if i in keep]
        return new_working, new_session, new_long

    @staticmethod
    def _latest_round_working(working_all: List[Dict]) -> List[Dict]:
        """只取最新 round_idx 的工作记忆；无 round_idx 时退化为原列表。"""
        round_keyed = [w for w in working_all if "round_idx" in w]
        if not round_keyed:
            return working_all
        latest_round = max(w["round_idx"] for w in round_keyed)
        return [w for w in working_all
                if w.get("round_idx", latest_round) == latest_round]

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
                      max_tokens: Optional[int] = None) -> List[Dict]:
        """记忆注入钩子：超预算不静默截断，只保留工作记忆并显式留痕。

        完整的可重算压缩走 ContextAssembler（增量2）。这里保留兼容签名，
        超预算时不再静默丢弃会话/长期记忆——写一条 context_compacted
        事件（含前后 hash），让删减可审计、可回放。

        v5.8 P0 补（P0-3）：预算以 Session.max_context_tokens 为准（不再硬编码
        8000），并在注入后回写 current_context_tokens，使"名义预算"与"实际
        占用"闭环。
        """
        session = self._sessions.get(session_id)
        budget = max_tokens if max_tokens is not None else (
            session.max_context_tokens if session is not None else 8000)
        ctx = self.get_memory_for_agent(session_id, agent_role)
        if ctx.estimated_tokens > budget:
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
        if session is not None:
            # 回写实际注入占用的 token（用真实计数，含估算标记）。
            actual_tokens = ctx.estimated_tokens
            session.current_context_tokens = actual_tokens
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

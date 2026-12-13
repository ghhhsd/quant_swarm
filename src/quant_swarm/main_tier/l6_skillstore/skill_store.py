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
from quant_swarm.core.event_log import SqliteEventLog

from quant_swarm.core.events import SKILL_ACCEPTED, SKILL_COMMITTED, SKILL_DRAFT, SKILL_REJECTED

class SkillStore:
    """技能库（投影视图 + 状态机）。"""

    def __init__(self, event_log: SqliteEventLog, replay_context=None):
        """``replay_context`` 可选（Q85 §5 第5步 C 类）；None = 零行为变更。

        SkillStore 有 rebuild；状态机自身也按 (to_state, reason) 幂等重放，故命中
        时内存推进（transition）无害，只需抑制事件 append。未命中 RESUME 把
        ``_effect`` 原子并入写口那一次 SKILL_* append。
        """
        self.event_log = event_log
        self.replay_context = replay_context
        # P0：状态机与投影都从同一事件流按同一顺序重建，重启后不分叉。
        self.state_machine = SkillStateMachine()
        self.state_machine.rebuild(self.event_log)
        self.projector = SkillProjector(self.event_log)
        self.projector.rebuild()

    def _skill_gate(self, fid: str, state: str):
        """C 类 skill 写口前置判定（SKILL_OP，键 = fid + 目标状态）；off → None。"""
        if self.replay_context is None:
            return None
        from quant_swarm.core.effect.state_replay import (
            SKILL_OP, begin_state_write,
        )
        return begin_state_write(
            self.replay_context, self.event_log,
            op=SKILL_OP, scope={}, params={"fid": fid, "to_state": state},
        )

    def _emit_skill(self, gate, etype: str, payload: Dict[str, Any]):
        """按 gate append SKILL_* 并投影：命中跳过 append（只做内存投影），
        未命中把 ``_effect`` 原子并入同一次 append；off 走原路径。"""
        if gate is not None and not gate.should_execute:
            # 命中：RESUME 的 EFFECT_REPLAYED 已在 gate 内写；READ_ONLY 零 append。
            # 投影已由构造期 rebuild 包含该事件，不再 apply_event（避免重复）。
            return
        if gate is not None and gate.meta is not None:
            from quant_swarm.core.effect.event_meta import attach_effect
            payload = attach_effect(payload, gate.meta.to_payload())
            ev = self.event_log.append(etype, payload, scope=gate.meta.scope)
        else:
            ev = self.event_log.append(etype, payload)
        self.projector.apply_event(ev)

    def draft(self, fid: str, code: str, gate_params: Dict[str, Any],
              llm_calls: List[LLMCallRecord]) -> SkillProjection:
        gate = self._skill_gate(fid, "draft")
        ch = compute_skill_hash(code, gate_params, llm_calls)
        lh = llm_calls_hash(llm_calls)
        self._emit_skill(gate, SKILL_DRAFT, {
            "fid": fid,
            "code": code,
            "content_hash": ch,
            "gate_params": gate_params,
            "llm_calls_hash": lh,
            "llm_calls_count": len(llm_calls),
        })
        return self.projector.get(fid)

    def accept(self, fid: str, reason: str = "") -> StateTransition:
        gate = self._skill_gate(fid, "accepted")
        t = self.state_machine.transition(fid, SkillState.ACCEPTED, reason)
        self._emit_skill(gate, SKILL_ACCEPTED, {
            "fid": fid, "reason": reason,
            "idempotency_key": t.idempotency_key,
        })
        return t

    def commit(self, fid: str, reason: str = "") -> StateTransition:
        gate = self._skill_gate(fid, "committed")
        t = self.state_machine.transition(fid, SkillState.COMMITTED, reason)
        self._emit_skill(gate, SKILL_COMMITTED, {
            "fid": fid, "reason": reason,
            "idempotency_key": t.idempotency_key,
        })
        return t

    def reject(self, fid: str, reason: str = "") -> StateTransition:
        gate = self._skill_gate(fid, "rejected")
        t = self.state_machine.transition(fid, SkillState.REJECTED, reason)
        self._emit_skill(gate, SKILL_REJECTED, {
            "fid": fid, "reason": reason,
            "idempotency_key": t.idempotency_key,
        })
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
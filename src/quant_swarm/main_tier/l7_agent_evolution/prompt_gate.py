"""L7.4 PromptGate：Schema + 串行化 + smoke + shadow-apply + within-skill 复核。

v5.3 修正：
- P0-1：本层实现 within_skill_intercept_shift（不再依赖不存在的 ablation 函数）。
- P2-2：mde 从 MdeProvider（EfficacyBudgetRegistry）读。
- EventLog.query 不支持 filter，改客户端过滤。
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple

from core import events as flow_events
from core.skill.registry import SkillRegistry

from .frozen_params import VERIFICATION_PARAMS
from .schema import (
    PromptLearning, GateDecision, VerificationDecision, LearningAction,
    SerializationStatus, SecondLayerStatus,
)
from .serialization import SerializationManager
from .skill_state_tracker import (
    SkillStateTracker, _pending_applied, _query_with_filter,
)
from .within_skill_test import within_skill_intercept_shift
from .mde_provider import MdeProvider


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PromptGate:
    """确定性门控。"""

    def __init__(self, event_log, skill_registry: SkillRegistry,
                 tracker: SkillStateTracker, serialization: SerializationManager,
                 mde_provider: MdeProvider):
        self._event_log = event_log
        self._skill_registry = skill_registry
        self._tracker = tracker
        self._serialization = serialization
        self._mde_provider = mde_provider

    # ---- 第一层：Schema（含数字回查）-------------------------------------
    def _check_schema(self, learning: PromptLearning,
                      performance_facts: Dict[str, float]) -> Tuple[bool, Optional[str]]:
        skill = self._skill_registry.get(learning.target_skill)
        if skill is None:
            return False, f"Skill {learning.target_skill} 不存在"
        if getattr(skill.metadata, "layer", None) != "evolvable":
            return False, f"Skill {learning.target_skill} 不是 evolvable 层"
        # v5.6 批次 C：角色真相源的代码级裁判守卫。
        # 即使某 Skill 被错标为 evolvable，invariant 裁判仍永久拒绝进化。
        try:
            from core.role_taxonomy import is_referee
            if is_referee(learning.target_skill):
                return False, (
                    f"裁判角色 {learning.target_skill} 永久不可被 Learnings 修改"
                )
        except ImportError:  # pragma: no cover - taxonomy 为内置模块
            pass
        if not (20 <= len(learning.content) <= 300):
            return False, f"content 长度 {len(learning.content)} 不在 [20, 300]"
        if len(learning.justification) < 40:
            return False, f"justification 长度 {len(learning.justification)} < 40"
        if learning.action not in (LearningAction.APPEND, LearningAction.RETRACT):
            return False, f"action 非法: {learning.action}"

        numbers = re.findall(r"-?\d+\.?\d*", learning.justification)
        if not numbers:
            return False, "justification 不含数字"
        for num_str in numbers:
            num = float(num_str)
            matched = False
            for key, val in learning.referenced_facts.items():
                if abs(num - float(val)) < 0.01:
                    if key not in performance_facts:
                        return False, f"referenced_fact {key} 不在 performance_facts 中"
                    if abs(float(performance_facts[key]) - float(val)) > 0.01:
                        return False, (f"justification 数字 {num} 与 "
                                       f"performance_facts[{key}]="
                                       f"{performance_facts[key]} 不一致")
                    matched = True
                    break
            if not matched:
                return False, f"justification 中的数字 {num} 无法在 performance_facts 中核实"
        return True, None

    # ---- immediate smoke -------------------------------------------------
    def _immediate_smoke(self, learning: PromptLearning) -> bool:
        """立即 smoke：调 SkillExecutor.execute（含 required_tools 校验）。

        TODO(v5.4)：这不是真正的 smoke test（不跑 scripts/）。
        详见 core/skill/executor.py 的 TODO。
        """
        try:
            from core.skill.executor import SkillExecutor
            from core.tool.registry import ToolRegistry
            # 用一个空的 ToolRegistry（只验证 required_tools 存在性会失败，
            # 因为真实 Tool 未注册；这里只验证 Skill 存在 + 能构造 prompt）
            executor = SkillExecutor(self._skill_registry, ToolRegistry())
            result = executor.execute(
                learning.target_skill,
                learnings=learning.content,
                include_shadow=True,  # smoke 阶段允许 shadow
            )
            passed = result.ok
            error = result.error
        except Exception as e:
            passed, error = False, str(e)[:200]
        payload = {"proposal_id": learning.proposal_id,
                   "target_skill": learning.target_skill,
                   "passed": passed, "tested_at": _now_iso()}
        if error:
            payload["error"] = error
        self._event_log.append("prompt_learning_immediate_smoke", payload)
        return passed

    # ---- 应用主流程 -------------------------------------------------------
    def apply(self, learning: PromptLearning,
              performance_facts: Dict[str, float]) -> GateDecision:
        # 1) Schema
        schema_ok, schema_reason = self._check_schema(learning, performance_facts)
        if not schema_ok:
            self._event_log.append("prompt_learning_rejected", {
                "proposal_id": learning.proposal_id,
                "target_skill": learning.target_skill,
                "schema_ok": False, "schema_reject_reason": schema_reason,
                "rejected_at": _now_iso(),
            })
            return GateDecision(
                proposal_id=learning.proposal_id, applied=False,
                reason=schema_reason or "schema failed", schema_ok=False,
                schema_reject_reason=schema_reason,
                serialization_status=SerializationStatus.SKIPPED.value,
            )

        # 2) 串行化
        status, pos = self._serialization.try_acquire(
            learning.target_skill, learning.proposal_id)
        if status == SerializationStatus.QUEUED:
            return GateDecision(
                proposal_id=learning.proposal_id, applied=False,
                reason=f"排队等待，位置 {pos}", schema_ok=True,
                serialization_status=SerializationStatus.QUEUED.value,
                queue_position=pos,
            )

        # 3) immediate smoke
        if not self._immediate_smoke(learning):
            self._serialization.release(learning.target_skill, learning.proposal_id)
            return GateDecision(
                proposal_id=learning.proposal_id, applied=False,
                reason="immediate smoke 失败", schema_ok=True,
                serialization_status=SerializationStatus.ACQUIRED.value,
            )

        # 4) shadow-apply
        base = self._skill_registry.get(learning.target_skill)
        shadow_skill = base.inject_learnings(learning.content, mode="shadow")
        shadow_id = shadow_skill.shadow_id

        self._event_log.append("prompt_learning_applied", {
            "proposal_id": learning.proposal_id,
            "target_skill": learning.target_skill,
            "content": learning.content,
            "content_hash": learning.content_hash,
            "shadow_id": shadow_id, "mode": "shadow",
            "verified": False, "applied_at": _now_iso(),
            "applied_ts": time.time(),
        })
        return GateDecision(
            proposal_id=learning.proposal_id, applied=True,
            reason="shadow-applied, awaiting verification", schema_ok=True,
            second_layer=SecondLayerStatus.PENDING_VERIFICATION.value,
            serialization_status=SerializationStatus.ACQUIRED.value,
            shadow_applied=True, shadow_id=shadow_id,
        )

    # ---- 30 期后复核 -----------------------------------------------------
    def finalize(self, proposal_id: str) -> VerificationDecision:
        applied_events = _query_with_filter(
            self._event_log, "prompt_learning_applied",
            {"proposal_id": proposal_id})
        if not applied_events:
            raise ValueError(f"proposal {proposal_id} 未 applied")
        p = applied_events[0].payload
        skill = p["target_skill"]
        applied_at = p["applied_at"]
        try:
            applied_ts = float(p["applied_ts"])
        except (KeyError, TypeError, ValueError):
            applied_ts = datetime.fromisoformat(applied_at).timestamp()

        # 取该 skill 的最近评分（用 timestamp 过滤）
        all_grades = self._event_log.query("skill_graded")
        skill_grades = [g for g in all_grades
                        if g.payload.get("target_skill") == skill]
        # before：applied_at 之前的最近 N 条
        before = [g for g in skill_grades
                  if g.timestamp < applied_ts][-VERIFICATION_PARAMS.before_window:]
        # after：applied_at 之后的最近 N 条
        after = [g for g in skill_grades
                 if g.timestamp > applied_ts][:VERIFICATION_PARAMS.after_window]

        review_round = self._tracker.count_reviews(proposal_id) + 1
        if (len(before) < VERIFICATION_PARAMS.min_sample
                or len(after) < VERIFICATION_PARAMS.min_sample):
            decision = VerificationDecision(
                proposal_id=proposal_id, target_skill=skill,
                review_round=review_round, significant=False,
                shift=0.0, p_value=1.0, effect_size=0.0,
                sample_before=len(before), sample_after=len(after),
                reviewed_at=_now_iso(), counted_in_n=True,
            )
            self._event_log.append("prompt_learning_verification_result",
                                   decision.to_dict())
            self._emit_shadow_finalized(
                proposal_id, p.get("shadow_id"), decision)
            self._mark_verified(proposal_id, skill)
            self._serialization.release(skill, proposal_id)
            return decision

        mde = self._mde_provider.get_mde(skill)
        result = within_skill_intercept_shift(
            before_scores=[g.payload.get("skill_score", 0.0) for g in before],
            after_scores=[g.payload.get("skill_score", 0.0) for g in after],
            mde=mde,
        )
        decision = VerificationDecision(
            proposal_id=proposal_id, target_skill=skill,
            review_round=review_round,
            significant=bool(result.significant),
            shift=float(result.shift), p_value=float(result.p_value),
            effect_size=float(result.effect_size),
            sample_before=result.n_before, sample_after=result.n_after,
            reviewed_at=_now_iso(), counted_in_n=True,
        )
        self._event_log.append("prompt_learning_verification_result",
                               decision.to_dict())
        self._emit_shadow_finalized(
            proposal_id, p.get("shadow_id"), decision)

        if decision.significant and decision.shift > 0:
            self._promote(proposal_id, p.get("shadow_id"), decision)
        else:
            consecutive = self._count_consecutive_nonsignificant(proposal_id)
            if consecutive >= VERIFICATION_PARAMS.retract_after_consecutive_nonsignificant:
                self._retract(proposal_id, skill, p["content_hash"], decision)
        self._mark_verified(proposal_id, skill)
        self._serialization.release(skill, proposal_id)
        return decision

    def finalize_due(self) -> list:
        """复核所有待验证的 shadow Learnings（v5.4 事件驱动入口）。

        返回 VerificationDecision 列表。调用方可在每轮 L7 tick 或收到
        due 事件时触发，避免只看轮末扫描导致不规则间隔漏触发。
        """
        decisions = []
        for event in _pending_applied(self._event_log):
            proposal_id = event.payload.get("proposal_id")
            if not proposal_id:
                continue
            try:
                decisions.append(self.finalize(proposal_id))
            except ValueError:
                # 事件流里存在旧 applied 但无对应 proposal，跳过不阻断。
                continue
        return decisions

    def _emit_shadow_finalized(self, proposal_id: str, shadow_id: str,
                               decision: VerificationDecision) -> None:
        """统一写 shadow-finalize 事件，供 L7 与审计同时消费。"""
        self._event_log.append(flow_events.SHADOW_FINALIZED, {
            "proposal_id": proposal_id,
            "shadow_id": shadow_id or "",
            "target_skill": decision.target_skill,
            "significant": bool(decision.significant),
            "shift": float(decision.shift),
            "p_value": float(decision.p_value),
            "review_round": int(decision.review_round),
            "finalized_at": _now_iso(),
        })

    def _mark_verified(self, proposal_id: str, skill: str) -> None:
        """append-only 状态覆盖：写 verified=true 事件，解除永久 busy。"""
        self._event_log.append("prompt_learning_verified", {
            "proposal_id": proposal_id,
            "target_skill": skill,
            "verified": True,
            "verified_at": _now_iso(),
        })

    def _promote(self, proposal_id: str, shadow_id: str,
                 decision: VerificationDecision) -> None:
        self._event_log.append("prompt_learning_promoted", {
            "proposal_id": proposal_id, "shadow_id": shadow_id,
            "stat": decision.to_dict(), "promoted_at": _now_iso(),
        })

    def _retract(self, proposal_id: str, skill: str, content_hash: str,
                 decision: VerificationDecision) -> None:
        self._event_log.append("prompt_learning_retracted", {
            "proposal_id": proposal_id, "target_skill": skill,
            "content_hash": content_hash,
            "reason": "within_skill_shift_not_significant",
            "stat": decision.to_dict(), "retracted_at": _now_iso(),
        })

    def _count_consecutive_nonsignificant(self, proposal_id: str) -> int:
        events = _query_with_filter(
            self._event_log, "prompt_learning_verification_result",
            {"proposal_id": proposal_id})
        count = 0
        for e in reversed(events):
            if e.payload["significant"]:
                break
            count += 1
        return count

# v5.4 完成：finalize_due() 提供事件驱动复核入口，Orchestrator 的 L7 tick 会调用。
#   为什么：轮末扫描在轮次间隔不规则时可能漏触发。
#   预期阶段：v5.4
#   关联组件：orchestration/run_single_round.py
# v5.4 完成：before/after 已改为直接比较 event.timestamp(float)。
#   需改为直接比较 float。当前代码用 str(g.timestamp) < applied_at 有误。
#   预期阶段：v5.4
#   关联组件：prompt_gate.finalize
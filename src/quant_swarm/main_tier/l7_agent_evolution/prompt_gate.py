"""L7.4 PromptGate：Schema + 串行化 + smoke + shadow-apply + within-skill 复核。"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple

from core.skill.registry import SkillRegistry
from ablation.efficacy_budget import within_skill_intercept_shift

from .frozen_params import VERIFICATION_PARAMS
from .schema import (
    PromptLearning, GateDecision, VerificationDecision, LearningAction,
    SerializationStatus, SecondLayerStatus,
)
from .serialization import SerializationManager
from .skill_state_tracker import SkillStateTracker


def _now_iso() -> str:
    """当前 ISO 时间戳。"""
    return datetime.now(timezone.utc).isoformat()


class PromptGate:
    """确定性门控。"""

    def __init__(self, event_log, skill_registry: SkillRegistry,
                 tracker: SkillStateTracker, serialization: SerializationManager,
                 mde_lookup):
        self._event_log = event_log
        self._skill_registry = skill_registry
        self._tracker = tracker
        self._serialization = serialization
        self._mde_lookup = mde_lookup  # callable(skill_name) -> float

    # ---- 第一层：Schema（含新刀6 数字回查）-------------------------------
    def _check_schema(self, learning: PromptLearning,
                      performance_facts: Dict[str, float]) -> Tuple[bool, Optional[str]]:
        """Schema 校验。"""
        skill = self._skill_registry.get(learning.target_skill)
        if skill is None:
            return False, f"Skill {learning.target_skill} 不存在"
        if getattr(skill.metadata, "layer", None) != "evolvable":
            return False, f"Skill {learning.target_skill} 不是 evolvable 层"
        if not (20 <= len(learning.content) <= 300):
            return False, f"content 长度 {len(learning.content)} 不在 [20, 300]"
        if len(learning.justification) < 40:
            return False, f"justification 长度 {len(learning.justification)} < 40"
        if learning.action not in (LearningAction.APPEND, LearningAction.RETRACT):
            return False, f"action 非法: {learning.action}"

        # 新刀6：justification 中的数字必须回查 performance_facts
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

    # ---- 新刀4：immediate smoke ------------------------------------------
    def _immediate_smoke(self, learning: PromptLearning) -> bool:
        """应用后立即跑 smoke test，看语法/格式是否兼容（不声称效果验证）。"""
        from core.skill.executor import SkillExecutor
        try:
            executor = SkillExecutor(self._skill_registry)
            base = self._skill_registry.get(learning.target_skill)
            skill = base.inject_learnings(learning.content, mode="shadow")
            executor.smoke_test(skill, scenarios=["empty_input", "malformed_input"])
            passed, error = True, None
        except Exception as e:
            passed, error = False, str(e)[:200]
        payload = {"proposal_id": learning.proposal_id,
                   "target_skill": learning.target_skill,
                   "passed": passed, "tested_at": _now_iso()}
        if error:
            payload["error"] = error
        self._event_log.append("prompt_learning_immediate_smoke", payload)
        return passed

    # ---- 应用主流程（新刀1a + 新刀5）------------------------------------
    def apply(self, learning: PromptLearning,
              performance_facts: Dict[str, float]) -> GateDecision:
        """门控应用主流程。"""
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

        # 2) 串行化（新刀1a）
        status, pos = self._serialization.try_acquire(
            learning.target_skill, learning.proposal_id)
        if status == SerializationStatus.QUEUED:
            return GateDecision(
                proposal_id=learning.proposal_id, applied=False,
                reason=f"排队等待，位置 {pos}", schema_ok=True,
                serialization_status=SerializationStatus.QUEUED.value,
                queue_position=pos,
            )

        # 3) immediate smoke（新刀4）
        if not self._immediate_smoke(learning):
            self._serialization.release(learning.target_skill, learning.proposal_id)
            return GateDecision(
                proposal_id=learning.proposal_id, applied=False,
                reason="immediate smoke 失败", schema_ok=True,
                serialization_status=SerializationStatus.ACQUIRED.value,
            )

        # 4) shadow-apply（新刀5）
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
        })
        return GateDecision(
            proposal_id=learning.proposal_id, applied=True,
            reason="shadow-applied, awaiting verification", schema_ok=True,
            second_layer=SecondLayerStatus.PENDING_VERIFICATION.value,
            serialization_status=SerializationStatus.ACQUIRED.value,
            shadow_applied=True, shadow_id=shadow_id,
        )

    # ---- 30 期后复核（新刀1a + 新刀3 + 新刀5 转正/撤回）------------------
    def finalize(self, proposal_id: str) -> VerificationDecision:
        """30 期后调用：影子复核显著转正，不显著撤回。"""
        applied_events = self._event_log.query(
            "prompt_learning_applied", filter={"proposal_id": proposal_id})
        if not applied_events:
            raise ValueError(f"proposal {proposal_id} 未 applied")
        p = applied_events[0].payload
        skill = p["target_skill"]
        applied_at = p["applied_at"]

        before = self._event_log.query_skill_grades(skill, before=applied_at,
                                                    limit=VERIFICATION_PARAMS.before_window)
        after = self._event_log.query_skill_grades(skill, after=applied_at,
                                                   limit=VERIFICATION_PARAMS.after_window)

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
            self._event_log.append("prompt_learning_verification_result", decision.to_dict())
            return decision

        result = within_skill_intercept_shift(
            before_scores=[g.payload.get("skill_score", 0.0) for g in before],
            after_scores=[g.payload.get("skill_score", 0.0) for g in after],
            mde=self._mde_lookup(skill),
        )
        decision = VerificationDecision(
            proposal_id=proposal_id, target_skill=skill,
            review_round=review_round,
            significant=bool(result["significant"]),
            shift=float(result["shift"]), p_value=float(result["p_value"]),
            effect_size=float(result["effect_size"]),
            sample_before=len(before), sample_after=len(after),
            reviewed_at=_now_iso(), counted_in_n=True,
        )
        # 新刀3：每次复核都写 verification_result（含 false）
        self._event_log.append("prompt_learning_verification_result", decision.to_dict())

        # 转正 / 撤回判定
        if decision.significant and decision.shift > 0:
            self._promote(proposal_id, p.get("shadow_id"), decision)
        else:
            consecutive = self._count_consecutive_nonsignificant(proposal_id)
            if consecutive >= VERIFICATION_PARAMS.retract_after_consecutive_nonsignificant:
                self._retract(proposal_id, skill, p["content_hash"], decision)
        self._serialization.release(skill, proposal_id)
        return decision

    def _promote(self, proposal_id: str, shadow_id: str,
                 decision: VerificationDecision) -> None:
        """影子转正（只写事件，不操作 Registry）。"""
        self._event_log.append("prompt_learning_promoted", {
            "proposal_id": proposal_id, "shadow_id": shadow_id,
            "stat": decision.to_dict(), "promoted_at": _now_iso(),
        })

    def _retract(self, proposal_id: str, skill: str, content_hash: str,
                 decision: VerificationDecision) -> None:
        """撤回（只写事件，不操作 Registry）。"""
        self._event_log.append("prompt_learning_retracted", {
            "proposal_id": proposal_id, "target_skill": skill,
            "content_hash": content_hash,
            "reason": "within_skill_shift_not_significant",
            "stat": decision.to_dict(), "retracted_at": _now_iso(),
        })

    def _count_consecutive_nonsignificant(self, proposal_id: str) -> int:
        """最近连续不显著的复核次数。"""
        events = self._event_log.query(
            "prompt_learning_verification_result", filter={"proposal_id": proposal_id})
        count = 0
        for e in reversed(events):
            if e.payload["significant"]:
                break
            count += 1
        return count

# TODO(v5.3): finalize() 的调度由 Orchestrator 在 applied_at + 30 期后触发。
#   为什么：当前 finalize 是手动调用，需在 run_single_round 末尾检查 pending 列表。
#   预期阶段：P2（PromptGate 第二层上线后）
#   关联组件：orchestration/run_single_round.py
# TODO(v5.3): _mde_lookup 由 ablation.efficacy_budget 提供，不硬编码。
#   为什么：mde 必须由经济先验反推（v3.3 纪律），不能自我申报。
#   预期阶段：P2
#   关联组件：ablation/efficacy_budget.py
# TODO(v5.3): within_skill_intercept_shift 的签名需与 ablation.efficacy_budget 对齐。
#   为什么：v5.1 的 ablation 模块已有该方法，但签名可能不同，需核验。
#   预期阶段：P0（PromptGate 第二层实现前）
#   关联组件：ablation/efficacy_budget.py
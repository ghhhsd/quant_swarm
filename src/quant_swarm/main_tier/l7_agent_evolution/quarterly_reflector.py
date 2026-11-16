"""L7.3 QuarterlyReflector：每 90 天反思，七步 CoT（1-6 代码，7 LLM）。"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Any

from .frozen_params import FROZEN_GRADING_PARAMS
from .schema import PromptLearning, LearningAction
from .skill_state_tracker import SkillStateTracker


# evolvable 层 Skill 白名单（invariant 层不可学）
EVOLVABLE_SKILLS = {
    "analyst-technical", "analyst-fundamental",
    "debate-bull", "debate-bear", "codegen",
}
INVARIANT_SKILLS = {"validator", "risk_guard", "position_reviewer"}
MAX_PROPOSALS = 3


@dataclass
class ReflectionResult:
    """季度反思结果。"""
    proposals: List[PromptLearning]
    performance_facts: Dict[str, Any]
    theme_audit: Dict[str, Any]
    loss_autopsy: Dict[str, Any]
    self_portrait: Dict[str, Any]
    gap_diagnosis: Dict[str, Any]
    prompt_audit: Dict[str, Any]
    reasoning: str


class QuarterlyReflector:
    """季度反思器（七步 CoT）。"""

    def __init__(self, event_log, skill_state_tracker: SkillStateTracker, llm_client):
        self._event_log = event_log
        self._tracker = skill_state_tracker
        self._llm = llm_client

    def reflect(self, round_idx: int) -> ReflectionResult:
        """执行季度反思，输出至多 3 条提案。"""
        grades = self._event_log.query("skill_graded", limit=90)
        if len(grades) < 90 and round_idx % 90 != 0:
            return ReflectionResult([], {}, {}, {}, {}, {}, {}, "样本不足，跳过")

        # 步骤 1-6：代码计算
        facts = self._step1_performance_facts(grades)
        theme = self._step2_theme_audit(grades)
        autopsy = self._step3_loss_autopsy(grades)
        portrait = self._step4_self_portrait(grades)
        gap = self._step5_gap_diagnosis(portrait, facts)
        audit = self._step6_prompt_audit(gap)

        # 步骤 7：LLM 归纳
        proposals, reasoning = self._step7_propose(
            facts, theme, autopsy, portrait, gap, audit, round_idx)

        return ReflectionResult(
            proposals=proposals[:MAX_PROPOSALS],
            performance_facts=facts, theme_audit=theme,
            loss_autopsy=autopsy, self_portrait=portrait,
            gap_diagnosis=gap, prompt_audit=audit, reasoning=reasoning,
        )

    # ---- 步骤 1：性能事实（代码）-----------------------------------------
    def _step1_performance_facts(self, grades) -> Dict[str, Any]:
        if not grades:
            return {}
        scores = [g.payload.get("realized_sharpe_adjusted", 0.0) for g in grades]
        codegen = [g.payload.get("codegen_quality", 0.0) for g in grades]
        debate = [g.payload.get("debate_quality", 0.0) for g in grades]
        return {
            "sharpe_mean": sum(scores) / len(scores),
            "sharpe_min": min(scores), "sharpe_max": max(scores),
            "codegen_pass_rate": sum(codegen) / len(codegen),
            "debate_quality_mean": sum(debate) / len(debate),
            "n_grades": len(grades),
        }

    # ---- 步骤 2：主题审计（代码）-----------------------------------------
    def _step2_theme_audit(self, grades) -> Dict[str, Any]:
        by_cause: Dict[str, int] = {}
        for g in grades:
            cause = g.payload.get("root_cause") or "unknown"
            by_cause[cause] = by_cause.get(cause, 0) + 1
        total = sum(by_cause.values()) or 1
        return {k: {"count": v, "ratio": v / total} for k, v in by_cause.items()}

    # ---- 步骤 3：损失尸检（代码，从快照读）-------------------------------
    def _step3_loss_autopsy(self, grades) -> Dict[str, Any]:
        losses = [g.payload for g in grades
                  if g.payload.get("realized_sharpe_adjusted", 0.0) < 0]
        return {"n_losses": len(losses),
                "sample_fids": [g.get("fid") for g in losses[:5]]}

    # ---- 步骤 4：五轴自画像（代码）---------------------------------------
    def _step4_self_portrait(self, grades) -> Dict[str, Any]:
        by_skill: Dict[str, List[float]] = {}
        for g in grades:
            skill = g.payload.get("target_skill", "unknown")
            by_skill.setdefault(skill, []).append(g.payload.get("realized_sharpe_adjusted", 0.0))
        return {s: {"mean_sharpe": sum(v) / len(v), "n": len(v)}
                for s, v in by_skill.items()}

    # ---- 步骤 5：差距诊断（代码 + LLM 归因标签）--------------------------
    def _step5_gap_diagnosis(self, portrait, facts) -> Dict[str, Any]:
        if not portrait:
            return {}
        weakest = min(portrait.items(), key=lambda kv: kv[1]["mean_sharpe"])
        return {"weakest_skill": weakest[0],
                "weakest_mean_sharpe": weakest[1]["mean_sharpe"]}

    # ---- 步骤 6：现有提示词审计（代码）-----------------------------------
    def _step6_prompt_audit(self, gap) -> Dict[str, Any]:
        weakest = gap.get("weakest_skill")
        if not weakest:
            return {}
        existing = self._tracker.get_all_learnings(weakest)
        return {"skill": weakest, "n_existing_learnings": len(existing),
                "existing_hashes": [hashlib.sha256(c.encode()).hexdigest()[:8]
                                    for _, c in existing]}

    # ---- 步骤 7：LLM 提案 -------------------------------------------------
    def _step7_propose(self, facts, theme, autopsy, portrait, gap, audit,
                       round_idx) -> tuple[List[PromptLearning], str]:
        prompt = self._build_reflection_prompt(
            facts, theme, autopsy, portrait, gap, audit)
        raw = self._llm.complete(prompt)  # 返回 JSON 列表
        proposals: List[PromptLearning] = []
        for i, item in enumerate(raw.get("proposals", [])[:MAX_PROPOSALS]):
            target = item.get("target_skill", "")
            if target not in EVOLVABLE_SKILLS:
                continue  # invariant 层或不存在，跳过
            content = item.get("content", "")
            justification = item.get("justification", "")
            referenced = item.get("referenced_facts", {})
            if not (20 <= len(content) <= 300):
                continue
            if len(justification) < 40:
                continue
            batch = f"q{round_idx}"
            chash = hashlib.sha256(content.encode()).hexdigest()
            pid = f"{batch}:{target}:{chash[:8]}:{i}"
            proposals.append(PromptLearning(
                proposal_id=pid, target_skill=target,
                action=LearningAction.APPEND, content=content,
                justification=justification, confidence=float(item.get("confidence", 0.5)),
                content_hash=chash, batch_id=batch,
                proposed_at=datetime.now(timezone.utc).isoformat(),
                referenced_facts=referenced,
            ))
        return proposals, raw.get("reasoning", "")

    def _build_reflection_prompt(self, facts, theme, autopsy, portrait,
                                 gap, audit) -> str:
        return f"""你是量化研究团队的季度反思器。基于以下由代码计算的事实，提出至多 3 条 Skill Learnings 改进建议。

性能事实：{facts}
主题审计：{theme}
损失尸检：{autopsy}
五轴自画像：{portrait}
差距诊断：{gap}
现有 Learnings 审计：{audit}

要求：
1. 只能针对 evolvable 层 Skill（{sorted(EVOLVABLE_SKILLS)}）。
2. content 20-300 字；justification >= 40 字且含数字。
3. justification 中的每个数字必须来自上述事实，并在 referenced_facts 中给出 {{"fact_key": value}}。
4. 输出 JSON: {{"proposals": [...], "reasoning": "..."}}
"""

# TODO(v5.3): _step7_propose 的 LLM 输出需做防御性解析（严格，不做容错）。
#   为什么：v5.1 的 AuditedLLMClient.defensive_parser 已实现严格解析，此处直接复用。
#   预期阶段：P1
#   关联组件：core/llm/defensive_parser.py
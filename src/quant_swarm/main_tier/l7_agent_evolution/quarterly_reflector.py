"""L7.3 QuarterlyReflector：每 90 天反思，七步 CoT（1-6 代码，7 LLM）。

v5.3 P1-2：
- 复用 core/llm/defensive_parser.DefensiveParser.parse_json_block（严格解析）。
- 复用 main_tier/l2_agents/schema.validate_schema 做二次校验（REFLECTION_SCHEMA）。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Any

from quant_swarm.core.llm import AuditedLLMClient, Priority
from quant_swarm.main_tier.l2_agents.schema import REFLECTION_SCHEMA, validate_schema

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
        grades = self._event_log.query("skill_graded")
        grades = grades[-90:]  # 最近 90 条
        if len(grades) < 90 and round_idx % 90 != 0:
            return ReflectionResult([], {}, {}, {}, {}, {}, {}, "样本不足，跳过")

        facts = self._step1_performance_facts(grades)
        theme = self._step2_theme_audit(grades)
        autopsy = self._step3_loss_autopsy(grades)
        portrait = self._step4_self_portrait(grades)
        gap = self._step5_gap_diagnosis(portrait, facts)
        audit = self._step6_prompt_audit(gap)
        proposals, reasoning = self._step7_propose(
            facts, theme, autopsy, portrait, gap, audit, round_idx)

        return ReflectionResult(
            proposals=proposals[:MAX_PROPOSALS],
            performance_facts=facts, theme_audit=theme,
            loss_autopsy=autopsy, self_portrait=portrait,
            gap_diagnosis=gap, prompt_audit=audit, reasoning=reasoning,
        )

    # ---- 步骤 1-6：代码计算 ----------------------------------------------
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

    def _step2_theme_audit(self, grades) -> Dict[str, Any]:
        by_cause: Dict[str, int] = {}
        for g in grades:
            cause = g.payload.get("root_cause") or "unknown"
            by_cause[cause] = by_cause.get(cause, 0) + 1
        total = sum(by_cause.values()) or 1
        return {k: {"count": v, "ratio": v / total} for k, v in by_cause.items()}

    def _step3_loss_autopsy(self, grades) -> Dict[str, Any]:
        losses = [g.payload for g in grades
                  if g.payload.get("realized_sharpe_adjusted", 0.0) < 0]
        return {"n_losses": len(losses),
                "sample_fids": [g.get("fid") for g in losses[:5]]}

    def _step4_self_portrait(self, grades) -> Dict[str, Any]:
        by_skill: Dict[str, List[float]] = {}
        for g in grades:
            skill = g.payload.get("target_skill", "unknown")
            by_skill.setdefault(skill, []).append(
                g.payload.get("realized_sharpe_adjusted", 0.0))
        return {s: {"mean_sharpe": sum(v) / len(v), "n": len(v)}
                for s, v in by_skill.items()}

    def _step5_gap_diagnosis(self, portrait, facts) -> Dict[str, Any]:
        if not portrait:
            return {}
        weakest = min(portrait.items(), key=lambda kv: kv[1]["mean_sharpe"])
        return {"weakest_skill": weakest[0],
                "weakest_mean_sharpe": weakest[1]["mean_sharpe"]}

    def _step6_prompt_audit(self, gap) -> Dict[str, Any]:
        weakest = gap.get("weakest_skill")
        if not weakest:
            return {}
        existing = self._tracker.get_all_learnings(weakest)
        return {"skill": weakest, "n_existing_learnings": len(existing),
                "existing_hashes": [hashlib.sha256(c.encode()).hexdigest()[:8]
                                    for _, c in existing]}

    # ---- 步骤 7：LLM 提案（v5.3 P1-2）------------------------------------
    def _step7_propose(self, facts, theme, autopsy, portrait, gap, audit,
                       round_idx) -> tuple[List[PromptLearning], str]:
        prompt = self._build_reflection_prompt(
            facts, theme, autopsy, portrait, gap, audit)
        # v5.5：统一走 AuditedLLMClient（指纹/快照/事件/限流全生效）。
        # schema 交给内核用 DefensiveParser.parse_structured 做本地严格解析。
        try:
            resp = self._llm.complete_sync(
                messages=[{"role": "user", "content": prompt}],
                schema=REFLECTION_SCHEMA,
                trace_id=f"quarterly_reflection_q{round_idx}",
                priority=Priority.EXPLORATION,
            )
        except Exception as e:
            return [], f"llm failed: {e}"
        if not resp.ok:
            return [], f"llm failed: {resp.error}"
        raw = resp.data
        if not isinstance(raw, dict):
            return [], "parse failed: 结构化输出缺失"
        # 二次校验（REFLECTION_SCHEMA，兼容未接 schema 的桩后端）
        ok, reason = validate_schema(raw, REFLECTION_SCHEMA)
        if not ok:
            return [], f"schema failed: {reason}"

        proposals: List[PromptLearning] = []
        for i, item in enumerate(raw.get("proposals", [])[:MAX_PROPOSALS]):
            target = item.get("target_skill", "")
            if target not in EVOLVABLE_SKILLS:
                continue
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
            # v5.7 E2：scope 由 reflector 提议，PromptGate 校验合法性。
            # 默认 skill_global；窄条件经验须显式给 scope_value。
            from quant_swarm.core.skill.learnings_governance import normalize_scope
            raw_scope = str(item.get("scope", "skill_global"))
            scope = normalize_scope(raw_scope) or "skill_global"
            scope_value = str(item.get("scope_value", ""))
            if scope != "skill_global" and not scope_value:
                continue  # 缺作用面锚点 → 跳过（fail-closed）
            proposals.append(PromptLearning(
                proposal_id=pid, target_skill=target,
                action=LearningAction.APPEND, content=content,
                justification=justification,
                confidence=float(item.get("confidence", 0.5)),
                content_hash=chash, batch_id=batch,
                proposed_at=datetime.now(timezone.utc).isoformat(),
                referenced_facts=referenced,
                scope=scope, scope_value=scope_value,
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
4. v5.7：每条可带 scope ∈ {{skill_global,family_scoped,regime_scoped}}；
   非 skill_global 必须给 scope_value（家族名或 regime 名），否则丢弃。
5. 输出 JSON，字段名必须精确如下（缺字段会被本地 schema 校验拒绝）：
   {{
     "proposals": [
       {{
         "target_skill": "<evolvable skill 名>",
         "content": "<20-300 字改进内容>",
         "justification": "<>=40 字理由，含数字>",
         "confidence": <0-1 小数>,
         "referenced_facts": {{"<fact_key>": <value>}}
       }}
     ],
     "reasoning": "<一句话说明取舍>"
   }}
   target_skill 只能取上述 evolvable 名单里的值；confidence 是 0~1 小数。
"""
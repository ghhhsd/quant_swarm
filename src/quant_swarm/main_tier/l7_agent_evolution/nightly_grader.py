"""L7.2 NightlyGrader：每日评分，realized_sharpe 先 regime-adjusted。

v5.3 P0-3：skill_graded 事件写入 skill_score 字段（供 within-skill 复核消费）。
"""
from __future__ import annotations

from typing import Optional

from quant_swarm.core.research.research_policy import ResearchPolicy

from .frozen_params import GRADING_PARAMS
from .schema import NightlyGrade

from quant_swarm.core.events import SKILL_GRADED

def compute_debate_quality(divergence: float) -> float:
    """辩论质量：分歧度 0.15-0.5 之间为最佳（参数冻结）。"""
    p = GRADING_PARAMS
    if (p.debate_quality_divergence_optimal_low
            <= divergence
            <= p.debate_quality_divergence_optimal_high):
        return p.debate_quality_score_optimal
    elif divergence < p.debate_quality_divergence_optimal_low:
        return p.debate_quality_score_too_low
    else:
        return p.debate_quality_score_too_high


def compute_skill_score(grade: NightlyGrade) -> float:
    """合成 Skill 级评分（合成权重是消融维度）。"""
    p = GRADING_PARAMS
    return (p.skill_score_weight_debate * grade.debate_quality
            + p.skill_score_weight_codegen * grade.codegen_quality
            + p.skill_score_weight_sharpe * grade.realized_sharpe_adjusted)


def adjust_sharpe(realized_sharpe: float, regime: str) -> float:
    """regime-adjusted Sharpe = 原始 Sharpe - 同 regime 基准 Sharpe。

    复用 v5.1 ResearchPolicy.get_regime_benchmark。
    """
    benchmark = ResearchPolicy.get_regime_benchmark(regime)
    return realized_sharpe - benchmark


class NightlyGrader:
    """夜间评分器。"""

    def __init__(self, event_log, research_policy: ResearchPolicy):
        self._event_log = event_log
        self._policy = research_policy

    def grade(
            self,
            date: str,
            fid: str,
            target_skill: str,
            debate_divergence: float,
            codegen_admitted: bool,
            realized_sharpe_raw: float,
            regime: str,
            root_cause: Optional[str] = None,
            eval_anchor: str = "",
    ) -> NightlyGrade:
        """执行单次评分并写入事件流。

        v5.3 P0-3：写入 skill_score 字段（供 within-skill 复核消费）。
        target_skill：该评分归属的 Skill（用于 within-skill 分组）。
        eval_anchor（v6.19）：本次评分所用 provider 模型段锚点。非空时写入
        skill_graded 事件，供 within-skill 复核做跨 provider 段断点检验——
        新旧模型的评分不得混在同一段内比较。缺省空串（向后兼容）。
        """
        debate_quality = compute_debate_quality(debate_divergence)
        codegen_quality = 1.0 if codegen_admitted else 0.0
        adjusted = adjust_sharpe(realized_sharpe_raw, regime)

        grade = NightlyGrade(
            date=date, fid=fid,
            debate_quality=debate_quality,
            codegen_quality=codegen_quality,
            realized_sharpe_raw=realized_sharpe_raw,
            realized_sharpe_adjusted=adjusted,
            regime=regime, root_cause=root_cause,
            event_log_ref="",
        )
        # 【v5.3 P0-3】写入 skill_score
        payload = grade.to_dict()
        payload["target_skill"] = target_skill
        payload["skill_score"] = compute_skill_score(grade)
        # 【v6.19】评分分段落点：provider 模型段锚点进事件，供跨段断点检验
        payload["eval_anchor"] = eval_anchor
        event = self._event_log.append(SKILL_GRADED, payload)
        return NightlyGrade(
            date=grade.date, fid=grade.fid,
            debate_quality=grade.debate_quality,
            codegen_quality=grade.codegen_quality,
            realized_sharpe_raw=grade.realized_sharpe_raw,
            realized_sharpe_adjusted=grade.realized_sharpe_adjusted,
            regime=grade.regime, root_cause=grade.root_cause,
            event_log_ref=getattr(event, "content_hash", ""),
        )

# TODO(v5.4): skill_graded 的 target_skill 目前由调用方传入；
#   若 NightlyGrade 需长期携带 target_skill，应加进 dataclass 而非仅事件 payload。
#   为什么：NightlyGrade 是评分值对象，target_skill 是归属标签，两者语义不同。
#   预期阶段：v5.4
#   关联组件：schema.NightlyGrade
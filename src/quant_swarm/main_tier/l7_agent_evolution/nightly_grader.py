"""L7.2 NightlyGrader：每日评分，realized_sharpe 先 regime-adjusted。"""
from __future__ import annotations

from typing import Optional

from core.research.research_policy import ResearchPolicy

from .frozen_params import FROZEN_GRADING_PARAMS
from .schema import NightlyGrade


def compute_debate_quality(divergence: float) -> float:
    """辩论质量：分歧度 0.15-0.5 之间为最佳（参数冻结）。"""
    p = FROZEN_GRADING_PARAMS
    if p.debate_quality_divergence_optimal_low <= divergence <= p.debate_quality_divergence_optimal_high:
        return p.debate_quality_score_optimal
    elif divergence < p.debate_quality_divergence_optimal_low:
        return p.debate_quality_score_too_low
    else:
        return p.debate_quality_score_too_high


def compute_skill_score(grade: NightlyGrade) -> float:
    """合成 Skill 级评分（合成权重是消融维度）。"""
    p = FROZEN_GRADING_PARAMS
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
            debate_divergence: float,
            codegen_admitted: bool,
            realized_sharpe_raw: float,
            regime: str,
            root_cause: Optional[str] = None,
    ) -> NightlyGrade:
        """执行单次评分并写入事件流。"""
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
            event_log_ref="",  # 下面 append 后回填
        )
        event = self._event_log.append("skill_graded", grade.to_dict())
        # 回填 event_log_ref（事件 id 由 event_log 返回）
        return NightlyGrade(
            date=grade.date, fid=grade.fid,
            debate_quality=grade.debate_quality,
            codegen_quality=grade.codegen_quality,
            realized_sharpe_raw=grade.realized_sharpe_raw,
            realized_sharpe_adjusted=grade.realized_sharpe_adjusted,
            regime=grade.regime, root_cause=grade.root_cause,
            event_log_ref=event.event_id,
        )

# TODO(v5.3): skill_graded 事件需带 skill_score 字段（供 within-skill 复核用）。
#   为什么：当前 NightlyGrade 不含 skill_score，compute_skill_score 是独立函数，
#   复核时需从事件流重算，效率低。应在写入时直接存 skill_score。
#   预期阶段：P1（PromptGate 第二层上线前）
#   关联组件：prompt_gate.finalize（消费 skill_score）
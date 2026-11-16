"""L7.2 NightlyGrader：每日评分，realized_sharpe 先 regime-adjusted。"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from core.research.research_policy import ResearchPolicy

from .frozen_params import FROZEN_GRADING_PARAMS
from .schema import NightlyGrade


def compute_debate_quality(divergence: float) -> float:
    p = FROZEN_GRADING_PARAMS
    if p.debate_quality_divergence_optimal_low <= divergence <= p.debate_quality_divergence_optimal_high:
        return p.debate_quality_score_optimal
    elif divergence < p.debate_quality_divergence_optimal_low:
        return p.debate_quality_score_too_low
    else:
        return p.debate_quality_score_too_high


def compute_skill_score(grade: NightlyGrade) -> float:
    p = FROZEN_GRADING_PARAMS
    return (p.skill_score_weight_debate * grade.debate_quality
            + p.skill_score_weight_codegen * grade.codegen_quality
            + p.skill_score_weight_sharpe * grade.realized_sharpe_adjusted)


def adjust_sharpe(realized_sharpe: float, regime: str) -> float:
    """regime-adjusted Sharpe = 原始 Sharpe - 同 regime 基准 Sharpe。"""
    benchmark = ResearchPolicy.get_regime_benchmark(regime)
    return realized_sharpe - benchmark


class NightlyGrader:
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
        debate_quality = compute_debate_quality(debate_divergence)
        codegen_quality = 1.0 if codegen_admitted else 0.0
        adjusted = adjust_sharpe(realized_sharpe_raw, regime)

        grade = NightlyGrade(
            date=date,
            fid=fid,
            debate_quality=debate_quality,
            codegen_quality=codegen_quality,
            realized_sharpe_raw=realized_sharpe_raw,
            realized_sharpe_adjusted=adjusted,
            regime=regime,
            root_cause=root_cause,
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
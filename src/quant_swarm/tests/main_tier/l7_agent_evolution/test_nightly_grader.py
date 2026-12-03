"""NightlyGrader 测试：regime-adjusted。"""
import pytest
from quant_swarm.main_tier.l7_agent_evolution.nightly_grader import (
    compute_debate_quality, adjust_sharpe, compute_skill_score,
)
from quant_swarm.main_tier.l7_agent_evolution.schema import NightlyGrade


def test_debate_quality_optimal_range():
    """分歧度 0.15-0.5 之间为最佳。"""
    assert compute_debate_quality(0.3) == 1.0
    assert compute_debate_quality(0.1) == 0.7
    assert compute_debate_quality(0.6) == 0.5


def test_adjust_sharpe_uses_regime_benchmark():
    """regime-adjusted 减去同 regime 基准。"""
    adjusted = adjust_sharpe(1.5, "bull")
    assert adjusted < 1.5  # bull 基准通常为正


def test_compute_skill_score_weights_sum_to_one():
    """合成权重之和为 1。"""
    from quant_swarm.main_tier.l7_agent_evolution.frozen_params import FROZEN_GRADING_PARAMS
    p = FROZEN_GRADING_PARAMS
    assert abs(p.skill_score_weight_debate + p.skill_score_weight_codegen
               + p.skill_score_weight_sharpe - 1.0) < 1e-9
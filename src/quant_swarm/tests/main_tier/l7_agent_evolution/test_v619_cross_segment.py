"""跨 provider 段断点检验（v6.19）。

背景：v6.0 的 ModelConfigRegistry 已实现 eval_anchor 分段原语
（ScorePoint / segment_scores / assert_series_same_segment），但从未接入
L7 的 within-skill 截距检验——before/after 评分序列若期间 provider 模型
变了（eval_anchor 变化），新旧模型的评分会被静默混在同一段比较，污染
结论。本版把分段原语接入 prompt_gate 的 within-skill 复核。

可失败断言（含负向对照）：
1. skill_graded 事件携带 eval_anchor（NightlyGrader.grade 写入）；
2. 同段（单一 eval_anchor）before/after → 正常放行（不拒绝）；
3. before 段内跨 provider 段（多个非空 eval_anchor）→ 硬拒绝，返回原因；
4. 负向对照：eval_anchor 为空的历史事件不触发拒绝（向后兼容旧数据）。
"""
from types import SimpleNamespace

import pytest

from quant_swarm.main_tier.l7_agent_evolution.nightly_grader import NightlyGrader
from quant_swarm.main_tier.l7_agent_evolution.prompt_gate import PromptGate


def _grade_event(eval_anchor, score=0.5, ts=1.0):
    """构造一个 skill_graded 事件（最小 payload + timestamp）。"""
    return SimpleNamespace(
        payload={"target_skill": "codegen", "skill_score": score,
                 "eval_anchor": eval_anchor},
        timestamp=ts,
    )


# ----------------------------------------------------------------------
# 1. skill_graded 事件携带 eval_anchor
# ----------------------------------------------------------------------
def test_skill_graded_carries_eval_anchor(log):
    from quant_swarm.core.research.research_policy import ResearchPolicy
    grader = NightlyGrader(log, ResearchPolicy())
    grader.grade(
        date="2026-01-01", fid="f1", target_skill="codegen",
        debate_divergence=0.3, codegen_admitted=True,
        realized_sharpe_raw=1.5, regime="bull",
        eval_anchor="qwen@qwen3.6-plus@qwen-plus@seg1",
    )
    grades = log.query("skill_graded")
    assert grades and grades[-1].payload["eval_anchor"] == (
        "qwen@qwen3.6-plus@qwen-plus@seg1")


def test_skill_graded_eval_anchor_defaults_empty(log):
    """负向对照：缺省 eval_anchor 为空串（向后兼容）。"""
    from quant_swarm.core.research.research_policy import ResearchPolicy
    grader = NightlyGrader(log, ResearchPolicy())
    grader.grade(
        date="2026-01-01", fid="f1", target_skill="codegen",
        debate_divergence=0.3, codegen_admitted=True,
        realized_sharpe_raw=1.5, regime="bull",
    )
    grades = log.query("skill_graded")
    assert grades[-1].payload["eval_anchor"] == ""


# ----------------------------------------------------------------------
# 2/3/4. _assert_same_provider_segment 的三种情形
# ----------------------------------------------------------------------
def _gate_for_assert(gate):
    """返回可直接调 _assert_same_provider_segment 的 gate。"""
    return gate


def test_same_segment_passes(gate):
    before = [_grade_event("qwen@m1@s1@seg1") for _ in range(3)]
    after = [_grade_event("qwen@m1@s1@seg1") for _ in range(3)]
    reason = gate._assert_same_provider_segment(
        before, after, "codegen", "p1")
    assert reason is None


def test_cross_segment_before_rejected(gate):
    before = [
        _grade_event("qwen@m1@s1@seg1"),
        _grade_event("qwen@m1@s2@seg2"),  # provider 模型段变了
        _grade_event("qwen@m1@s1@seg1"),
    ]
    after = [_grade_event("qwen@m1@s1@seg1") for _ in range(3)]
    reason = gate._assert_same_provider_segment(
        before, after, "codegen", "p1")
    assert reason is not None and "before" in reason and "跨 provider" in reason


def test_cross_segment_after_rejected(gate):
    before = [_grade_event("qwen@m1@s1@seg1") for _ in range(3)]
    after = [
        _grade_event("qwen@m1@s1@seg1"),
        _grade_event("qwen@m1@s3@seg3"),  # after 段内跨段
    ]
    reason = gate._assert_same_provider_segment(
        before, after, "codegen", "p1")
    assert reason is not None and "after" in reason


def test_empty_anchor_historical_events_ignored(gate):
    """负向对照：eval_anchor 为空的历史事件不触发跨段拒绝。"""
    before = [_grade_event("") for _ in range(3)]  # 历史空锚点
    after = [_grade_event("") for _ in range(3)]
    reason = gate._assert_same_provider_segment(
        before, after, "codegen", "p1")
    assert reason is None


def test_mixed_empty_and_anchor_only_counts_anchors(gate):
    """负向对照：空锚点 + 单一非空锚点混排，只按非空锚点分段（不误判）。"""
    before = [_grade_event(""), _grade_event("qwen@m1@s1@seg1"),
              _grade_event("")]
    after = [_grade_event("qwen@m1@s1@seg1")]
    reason = gate._assert_same_provider_segment(
        before, after, "codegen", "p1")
    assert reason is None

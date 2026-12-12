"""成本→收益反馈测试（G2 白纸决策：token 归因 + 成本→收益反馈）。

验证：
1. ``decide`` 纯函数：成本超阈值 + 零产出 → SUSPEND；成本超阈值 + 单因子
   成本高 → DEWEIGHT；否则 CONTINUE（无副作用，可独立测试）；
2. ``CostBenefitFeedback`` 归因账：累计各 agent 成本与收益，evaluate 产出
   建议并写 cost_benefit_feedback 事件；
3. 负向对照：不越权（只产出建议，不自己改权重）；非正产出输入拒绝；
   事件留痕可审计。
"""
from __future__ import annotations

import pytest

from quant_swarm.core import events as flow_events
from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog
from quant_swarm.core.ops.cost_benefit_feedback import (
    CostBenefitFeedback,
    FeedbackAction,
    FeedbackThresholds,
    decide,
)


@pytest.fixture
def event_log(tmp_path):
    return SqliteEventLog(str(tmp_path / "events.db"))


# ---------------------------------------------------------------------------
# decide 纯函数
# ---------------------------------------------------------------------------

def test_decide_suspend_when_high_cost_zero_yield():
    """成本超 suspend 阈值 + 零产出 → SUSPEND（反复试错零产出，停止喂预算）。"""
    assert decide(cost_cny=25.0, n_factors=0) is FeedbackAction.SUSPEND


def test_decide_deweight_when_high_cost_low_yield():
    """成本超 deweight 阈值 + 单因子成本高 → DEWEIGHT。"""
    # 成本 15 元（>10 阈值）、产出 1 因子，单因子成本 15（>5 阈值）→ 降权。
    assert decide(cost_cny=15.0, n_factors=1) is FeedbackAction.DEWEIGHT


def test_decide_continue_when_healthy():
    """成本低或单因子成本合理 → CONTINUE。"""
    assert decide(cost_cny=1.0, n_factors=3) is FeedbackAction.CONTINUE
    # 成本 15 元、产出 5 因子，单因子成本 3（<5 阈值）→ 继续。
    assert decide(cost_cny=15.0, n_factors=5) is FeedbackAction.CONTINUE


def test_decide_continue_when_high_yield_absorbs_cost():
    """高产出吸收高成本：单因子成本低于阈值 → 不降权。"""
    # 成本 30 元、产出 20 因子，单因子成本 1.5 → CONTINUE（不 SUSPEND，因产出>0）。
    assert decide(cost_cny=30.0, n_factors=20) is FeedbackAction.CONTINUE


def test_decide_respects_custom_thresholds():
    """阈值可配置，判定随阈值变化。"""
    t = FeedbackThresholds(cost_suspend_cny=100.0, cost_deweight_cny=50.0,
                           cost_per_factor_cny=10.0)
    # 成本 25 元在默认阈值下 SUSPEND，但在宽松阈值下 CONTINUE。
    assert decide(25.0, 0, t) is FeedbackAction.CONTINUE


# ---------------------------------------------------------------------------
# CostBenefitFeedback 归因账 + 事件留痕
# ---------------------------------------------------------------------------

def test_evaluate_suspend_writes_event(event_log):
    """反复试错零产出的 agent → SUSPEND，写 cost_benefit_feedback 事件。"""
    fb = CostBenefitFeedback(event_log)
    fb.record_cost("agent-a", 12.0)
    fb.record_cost("agent-a", 13.0)  # 累计 25 元，零产出
    decision = fb.evaluate("agent-a")

    assert decision.action is FeedbackAction.SUSPEND
    assert decision.agent_id == "agent-a"
    assert decision.n_factors == 0

    hits = [e for e in event_log.get_events()
            if e.event_type == flow_events.COST_BENEFIT_FEEDBACK]
    assert len(hits) == 1
    assert hits[0].payload["agent_id"] == "agent-a"
    assert hits[0].payload["action"] == "suspend"


def test_evaluate_deweight_after_yield(event_log):
    """有产出但单因子成本高 → DEWEIGHT。"""
    fb = CostBenefitFeedback(event_log)
    fb.record_cost("agent-b", 15.0)
    fb.record_yield("agent-b", 1)
    decision = fb.evaluate("agent-b")
    assert decision.action is FeedbackAction.DEWEIGHT


def test_evaluate_continue_when_productive(event_log):
    """高效 agent → CONTINUE，不降权。"""
    fb = CostBenefitFeedback(event_log)
    fb.record_cost("agent-c", 8.0)
    fb.record_yield("agent-c", 4)
    decision = fb.evaluate("agent-c")
    assert decision.action is FeedbackAction.CONTINUE


def test_unknown_agent_evaluates_continue(event_log):
    """负向对照：无任何记录的 agent → CONTINUE（未投入，无需反馈）。"""
    fb = CostBenefitFeedback(event_log)
    decision = fb.evaluate("never-seen")
    assert decision.action is FeedbackAction.CONTINUE
    assert decision.cost_cny == 0.0
    assert decision.n_factors == 0


def test_negative_yield_rejected(event_log):
    """负向对照：负产出输入拒绝（防静默吞错误）。"""
    fb = CostBenefitFeedback(event_log)
    with pytest.raises(ValueError):
        fb.record_yield("agent-d", -1)


def test_feedback_is_suggestion_not_mutation(event_log):
    """负向对照：反馈器只产出建议，不自己改权重/暂停（不越权）。

    验证：evaluate 之后没有任何「降权/暂停执行」的副作用事件，只有建议事件。
    """
    fb = CostBenefitFeedback(event_log)
    fb.record_cost("agent-e", 30.0)  # 零产出，超 suspend 阈值
    fb.evaluate("agent-e")

    # 唯一落的事件是 cost_benefit_feedback（建议），无任何「执行」类事件。
    types = {e.event_type for e in event_log.get_events()}
    assert flow_events.COST_BENEFIT_FEEDBACK in types
    # 不存在 weight 修改 / 暂停执行类事件（本模块不越权执行）。
    assert not any("weight" in t or "suspend" in t for t in types)

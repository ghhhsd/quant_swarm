"""成本→收益反馈（G2 白纸决策：token 归因 + 成本→收益反馈）。

白纸 v2 §G2 原文：把现有 cost_tracker/cost_budget_exceeded 从「记录」提升为
「一等公民反馈」——反复试错不产出因子的 agent 被经济性机制降权/暂停，而非
无限烧钱。

现状缺口（取证）：
- ``CostTracker.record(provider, input, output)`` 只按 provider 累计成本，
  **不归因到 agent（role）**，更不关联收益（有效因子产出）；
- ``cost_budget_exceeded`` 只做「每日总额熔断」，无「哪个 agent 烧钱低效」。

本模块补「成本→收益反馈」这一环，作为**纯函数决策器 + 事件留痕**：

- ``decide(cost_cny, n_factors, thresholds)``：纯函数，输入 agent 累计成本
  与有效因子产出，输出降权/暂停/继续三态建议，无副作用、可独立测试；
- ``CostBenefitFeedback``：有状态归因器（累计各 agent 成本与收益），
  ``evaluate()`` 产出 ``FeedbackDecision`` 并写 ``COST_BENEFIT_FEEDBACK`` 事件。

红线（对齐「反馈是一等公民，但不越权」）：
- 本模块只产出**建议**（降权/暂停/继续），**不自己改权重、不自己暂停**——
  权重修改/暂停执行归上层（编排/招募），避免反馈器越权改契约层；
- 成本归因是运维维度，不进指纹/N 口径/评分分段（对齐 cost_tracker 纪律）。
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from quant_swarm.core import events as flow_events


class FeedbackAction(enum.Enum):
    """成本→收益反馈动作。"""

    CONTINUE = "continue"      # 烧钱有效，继续
    DEWEIGHT = "deweight"      # 烧钱低效，降权（减少调用/降低优先级）
    SUSPEND = "suspend"        # 反复试错零产出，暂停（停止喂预算）


@dataclass(frozen=True)
class FeedbackThresholds:
    """反馈判定阈值（可配置，非硬编码真相）。"""

    cost_suspend_cny: float = 20.0    # 成本超此且零产出 → 暂停
    cost_deweight_cny: float = 10.0   # 成本超此 → 进入低效判定
    cost_per_factor_cny: float = 5.0  # 单因子成本超此 → 降权
    min_factors_for_suspend: int = 0  # 产出因子数 <= 此且成本超 suspend 阈值 → 暂停

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cost_suspend_cny": self.cost_suspend_cny,
            "cost_deweight_cny": self.cost_deweight_cny,
            "cost_per_factor_cny": self.cost_per_factor_cny,
            "min_factors_for_suspend": self.min_factors_for_suspend,
        }


def decide(
    cost_cny: float,
    n_factors: int,
    thresholds: Optional[FeedbackThresholds] = None,
) -> FeedbackAction:
    """纯函数：由 agent 累计成本与有效因子产出决定反馈动作。

    判定规则（顺序短路）：
    1. 成本超 suspend 阈值且产出 <= min_factors_for_suspend → SUSPEND（反复
       试错零/近零产出，停止喂预算，防无限烧钱）；
    2. 成本超 deweight 阈值，且单因子成本（cost/max(1,n_factors)）超
       cost_per_factor 阈值 → DEWEIGHT（烧钱低效，降权）；
    3. 否则 → CONTINUE。

    无副作用，可独立测试；是 CostBenefitFeedback.evaluate 的判定内核。
    """
    t = thresholds or FeedbackThresholds()
    if cost_cny > t.cost_suspend_cny and n_factors <= t.min_factors_for_suspend:
        return FeedbackAction.SUSPEND
    if cost_cny > t.cost_deweight_cny:
        per_factor = cost_cny / max(1, n_factors)
        if per_factor > t.cost_per_factor_cny:
            return FeedbackAction.DEWEIGHT
    return FeedbackAction.CONTINUE


@dataclass(frozen=True)
class FeedbackDecision:
    """一次成本→收益反馈决策（可审计，落事件）。"""

    agent_id: str
    cost_cny: float
    n_factors: int
    action: FeedbackAction
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "cost_cny": round(self.cost_cny, 6),
            "n_factors": self.n_factors,
            "action": self.action.value,
            "reason": self.reason,
        }


@dataclass
class _AgentLedger:
    """单 agent 的成本/收益累计账。"""

    cost_cny: float = 0.0
    n_factors: int = 0


class CostBenefitFeedback:
    """成本→收益反馈器：累计各 agent 成本与收益，产出降权/暂停建议。

    整合而非重造：金额委托 ``CostTracker`` 口径（成本归因由上层从事件流或
    CostTracker 提取后喂入本类），本类只做「归因账 + 决策 + 事件留痕」。
    """

    def __init__(
        self,
        event_log: Any,
        *,
        thresholds: Optional[FeedbackThresholds] = None,
    ):
        self.event_log = event_log
        self.thresholds = thresholds or FeedbackThresholds()
        self._ledgers: Dict[str, _AgentLedger] = {}

    def record_cost(self, agent_id: str, cost_cny: float) -> None:
        """累计某 agent 的成本（多次调用累加，不覆盖）。"""
        self._ledgers.setdefault(agent_id, _AgentLedger()).cost_cny += cost_cny

    def record_yield(self, agent_id: str, n_factors: int) -> None:
        """累计某 agent 的有效因子产出（正数，防御非正输入）。"""
        if n_factors < 0:
            raise ValueError(f"因子产出数不能为负: {n_factors}")
        self._ledgers.setdefault(agent_id, _AgentLedger()).n_factors += n_factors

    def evaluate(self, agent_id: str) -> FeedbackDecision:
        """评估某 agent 的成本→收益，产出建议并写事件。"""
        ledger = self._ledgers.get(agent_id)
        if ledger is None:
            # 无任何记录：视为零成本零产出，继续（未投入，无需反馈）。
            ledger = _AgentLedger()
        action = decide(ledger.cost_cny, ledger.n_factors, self.thresholds)
        reason = self._reason(action, ledger.cost_cny, ledger.n_factors)
        decision = FeedbackDecision(
            agent_id=agent_id,
            cost_cny=ledger.cost_cny,
            n_factors=ledger.n_factors,
            action=action,
            reason=reason,
        )
        self.event_log.append(
            flow_events.COST_BENEFIT_FEEDBACK,
            decision.to_dict(),
        )
        return decision

    def _reason(self, action: FeedbackAction, cost: float, n: int) -> str:
        if action is FeedbackAction.SUSPEND:
            return (
                f"成本 {cost:.4f} 元超 suspend 阈值 "
                f"{self.thresholds.cost_suspend_cny} 元且仅产出 {n} 因子，暂停"
            )
        if action is FeedbackAction.DEWEIGHT:
            per = cost / max(1, n)
            return (
                f"单因子成本 {per:.4f} 元超阈值 "
                f"{self.thresholds.cost_per_factor_cny} 元，降权"
            )
        return "成本收益健康，继续"


__all__ = [
    "FeedbackAction",
    "FeedbackThresholds",
    "FeedbackDecision",
    "decide",
    "CostBenefitFeedback",
]

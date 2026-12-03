"""v5.4 预算拆分与政策输入快照构建。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
import math

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core import events as flow_events
from quant_swarm.core.intake.schema import BudgetAllocation, PolicyInputsSnapshot


DEFAULT_BUDGET_LIMITS = {
    "user_max": 0.40,
    "agent_min": 0.40,
    "epsilon_min": 0.10,
    "epsilon_max": 0.20,
}


class BudgetSplit:
    """把总预算拆成 user_directed / agent_autonomous / epsilon_explore。

    不变量：
    - 用户份额不超过 user_max；
    - 自主份额不低于 agent_min；
    - epsilon 在 [epsilon_min, epsilon_max] 内（小样本无法同时满足时退化为 0）；
    - 三条通道之和恒等于 total_budget。
    """

    def __init__(self, limits: Optional[Dict[str, float]] = None):
        self.limits = dict(DEFAULT_BUDGET_LIMITS)
        if limits:
            self.limits.update(limits)

    def allocate(self, total_budget: int, phase: str = "cold_start",
                 counts: Optional[Dict[str, int]] = None) -> BudgetAllocation:
        n = max(0, int(total_budget))
        if n < 3:
            user = int(n * self.limits["user_max"])
            eps = 0
            agent = n - user - eps
            allocations = {
                "user_directed": user,
                "agent_autonomous": agent,
                "epsilon_explore": eps,
            }
            return BudgetAllocation(
                total_budget=n, allocations=allocations,
                limits={**self.limits, "phase": phase},
            )

        user_cap = math.floor(n * self.limits["user_max"] + 1e-9)
        agent_min = math.ceil(n * self.limits["agent_min"] - 1e-9)
        eps_min = math.ceil(n * self.limits["epsilon_min"] - 1e-9)
        eps_max = math.floor(n * self.limits["epsilon_max"] + 1e-9)
        eps_max = max(eps_min, eps_max)

        eps = min(eps_max, max(eps_min, n - user_cap - agent_min))
        user = min(user_cap, max(0, n - agent_min - eps))
        agent = n - user - eps
        if agent < agent_min:
            # 理论上不会发生；保留显式修正，防止浮点阈值把约束挤破。
            agent = agent_min
            user = min(user, n - agent - eps)

        allocations = {
            "user_directed": user,
            "agent_autonomous": agent,
            "epsilon_explore": n - user - agent,
        }
        return BudgetAllocation(
            total_budget=n, allocations=allocations,
            limits={**self.limits, "phase": phase},
        )


class PolicyInputBuilder:
    """从冻结配置 + 事件投影构造政策输入快照。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def build(self, ctx: Dict[str, Any]) -> PolicyInputsSnapshot:
        family_counts = dict(ctx.get("pool_family_counts") or {})
        if not family_counts:
            family_counts = self._family_counts_from_events()

        capacity_status = dict(ctx.get("capacity_status") or {})
        decay_signals: List[str] = list(ctx.get("recent_decay_signals") or [])
        if not decay_signals:
            decay_signals = self._decay_signals_from_events()

        snapshot = PolicyInputsSnapshot(
            family_counts=family_counts,
            regime=str(ctx.get("regime", "sideways")),
            capacity_status=capacity_status,
            recent_decay_signals=tuple(decay_signals),
            total_budget=int(ctx.get("total_budget", 4)),
            round_idx=int(ctx.get("round_idx", 1)),
            batch_id=str(ctx.get("batch_id", "")),
        )
        payload = snapshot.to_dict()
        payload["policy_inputs_hash"] = snapshot.content_hash()
        self.event_log.append(flow_events.POLICY_INPUTS_SNAPSHOT, payload)
        return snapshot

    def _family_counts_from_events(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for event in self.event_log.query("tree_node_added"):
            family = str(event.payload.get("family", "other"))
            counts[family] = counts.get(family, 0) + 1
        for event in self.event_log.query("narrative_intake_accepted"):
            family = str(event.payload.get("family", "other"))
            counts[family] = counts.get(family, 0) + 1
        return counts

    def _decay_signals_from_events(self) -> List[str]:
        signals: List[str] = []
        for event in self.event_log.query("factor_state_transition"):
            to_state = str(event.payload.get("to_state", ""))
            if to_state in ("decaying", "downweight", "retired"):
                signals.append(str(event.payload.get("fid", to_state)))
        return signals

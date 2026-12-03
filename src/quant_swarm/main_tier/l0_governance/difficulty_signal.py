"""
难度信号 → 搜索侧调整（v3.1 修正①）。

关键纪律：
- 难度信号只能调整"搜索侧"参数（探索配额、逻辑族切换、辩论预算）。
- 永远不能调整"验收侧"参数（阈值、DSR/FDR 门槛）。
- 搜索侧调整本身受预算约束。
- 连续低增长触发系统级告警，而非自动降门槛。
"""
from dataclasses import dataclass
from typing import Optional

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import DIFFICULTY_ESCALATION, DIFFICULTY_SIGNAL

@dataclass
class SearchSideAdjustment:
    """搜索侧调整建议。"""
    exploration_ratio: float
    family_rotation: bool
    debate_budget_multiplier: float
    reason: str
    escalate: bool = False


class DifficultySignal:
    """根据精英池补充速率调整搜索侧。"""

    def __init__(self, event_log: Optional[EventLog] = None,
                 low_threshold: float = 1.0,
                 high_threshold: float = 3.0):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.low_threshold = low_threshold
        self.high_threshold = high_threshold

    def evaluate(self, recent_growth: list) -> SearchSideAdjustment:
        if not recent_growth:
            return SearchSideAdjustment(0.2, False, 1.0, "无历史数据", False)

        avg = sum(recent_growth) / len(recent_growth)

        if avg < self.low_threshold:
            adj = SearchSideAdjustment(
                exploration_ratio=0.35,
                family_rotation=True,
                debate_budget_multiplier=1.3,
                reason=f"近 {len(recent_growth)} 轮平均净增长 {avg:.1f} < {self.low_threshold}",
                escalate=False,
            )
        elif avg > self.high_threshold:
            adj = SearchSideAdjustment(
                exploration_ratio=0.15,
                family_rotation=False,
                debate_budget_multiplier=0.9,
                reason=f"近 {len(recent_growth)} 轮平均净增长 {avg:.1f} > {self.high_threshold}",
                escalate=False,
            )
        else:
            adj = SearchSideAdjustment(
                exploration_ratio=0.20,
                family_rotation=False,
                debate_budget_multiplier=1.0,
                reason=f"近 {len(recent_growth)} 轮平均净增长 {avg:.1f} 在正常区间",
                escalate=False,
            )

        self.event_log.append(DIFFICULTY_SIGNAL, {
            "recent_growth": recent_growth,
            "avg": avg,
            "exploration_ratio": adj.exploration_ratio,
            "family_rotation": adj.family_rotation,
            "debate_budget_multiplier": adj.debate_budget_multiplier,
            "escalate": adj.escalate,
        })
        return adj

    def escalate_if_persistent(self, recent_growth: list,
                               n_rounds: int = 3) -> SearchSideAdjustment:
        """连续 n_rounds 轮低增长触发告警。"""
        adj = self.evaluate(recent_growth)
        if len(recent_growth) >= n_rounds:
            recent_n = recent_growth[-n_rounds:]
            if all(g <= self.low_threshold for g in recent_n):
                adj.escalate = True
                adj.reason += f"；连续 {n_rounds} 轮低于阈值，触发系统告警"
                self.event_log.append(DIFFICULTY_ESCALATION, {
                    "recent_growth": recent_n,
                    "message": "假设生成端质量不足，需上游换血（禁止降门槛）",
                })
        return adj
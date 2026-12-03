"""确定性 ResearchPolicy（v5.1：方向选择的可计算函数）。

关键设计：
1. 方向选择是确定性打分函数，不是"人 vs LLM"的二选一。
2. 输入：pool-state + regime + 容量读数 + 族配额
3. 输出：带配额的排序队列（下一轮投哪个族）
4. 可重算、可审计、可消融。
5. 人定打分权重（policy of the policy），机器算具体投向。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional
import hashlib
import json

from quant_swarm.ablation.regime_split import MarketRegime
from quant_swarm.core.config import GLOBAL_FAMILY_REGISTRY


@dataclass
class PolicyWeights:
    """Policy 打分权重（人定，可冻结可审计）。"""
    coverage_weight: float = 0.4
    regime_match_weight: float = 0.3
    capacity_headroom_weight: float = 0.2
    decay_signal_weight: float = 0.1

    def __post_init__(self):
        total = (self.coverage_weight + self.regime_match_weight
                 + self.capacity_headroom_weight + self.decay_signal_weight)
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"权重之和必须为 1，实际 {total}")

    def content_hash(self) -> str:
        return hashlib.sha256(
            json.dumps({
                "coverage": self.coverage_weight,
                "regime": self.regime_match_weight,
                "capacity": self.capacity_headroom_weight,
                "decay": self.decay_signal_weight,
            }, sort_keys=True).encode()
        ).hexdigest()


@dataclass
class FamilyScore:
    """单族打分结果。"""
    family: str
    coverage_score: float
    regime_match_score: float
    capacity_headroom_score: float
    decay_signal_score: float
    total_score: float
    rank: int = 0
    reason: str = ""


@dataclass
class ResearchPolicyResult:
    """ResearchPolicy 输出。"""
    ranked_families: List[FamilyScore]
    policy_hash: str
    policy_inputs: Dict[str, any]
    budget_allocation: Dict[str, int]


class ResearchPolicy:
    """确定性方向打分。"""

    def __init__(self, weights: Optional[PolicyWeights] = None):
        self.weights = weights or PolicyWeights()

    def compute(self, pool_family_counts: Optional[Dict[str, int]] = None,
                regime: str = "sideways",
                capacity_status: Optional[Dict[str, str]] = None,
                recent_decay_signals: Optional[List[str]] = None,
                total_budget: int = 50,
                pool=None) -> ResearchPolicyResult:
        """计算方向打分。

        pool 是旧 main_tier.l3_evolution 入口的兼容参数；权威实现只此一份。
        """
        if pool is not None and hasattr(pool, "family_breakdown"):
            pool_family_counts = pool.family_breakdown()
        pool_family_counts = dict(pool_family_counts or {})
        capacity_status = dict(capacity_status or {})
        recent_decay_signals = list(recent_decay_signals or [])

        # 冷启动降级：pool_family_counts 全 0 且无衰减信号时，退化为族先验配额，
        # policy_inputs 标 cold_start=True，属设计内降级而非错误。
        quota_dict = GLOBAL_FAMILY_REGISTRY.get_quota_dict()
        cold_start = (
            not any(pool_family_counts.values())
            and not recent_decay_signals
        )
        family_scores: List[FamilyScore] = []

        for family, quota in quota_dict.items():
            count = pool_family_counts.get(family, 0)
            coverage_ratio = count / max(quota, 1)
            coverage_score = 1.0 - coverage_ratio
            regime_score = self._regime_match(family, regime)
            cap_status = capacity_status.get(family, "healthy")
            capacity_score = self._capacity_score(cap_status)
            decay_score = 1.0 if family in recent_decay_signals else 0.5

            total = (
                    self.weights.coverage_weight * coverage_score
                    + self.weights.regime_match_weight * regime_score
                    + self.weights.capacity_headroom_weight * capacity_score
                    + self.weights.decay_signal_weight * decay_score
            )
            family_scores.append(FamilyScore(
                family=family,
                coverage_score=coverage_score,
                regime_match_score=regime_score,
                capacity_headroom_score=capacity_score,
                decay_signal_score=decay_score,
                total_score=total,
                reason=self._build_reason(
                    coverage_ratio, regime, cap_status,
                    family in recent_decay_signals),
            ))

        family_scores.sort(key=lambda x: -x.total_score)
        for i, fs in enumerate(family_scores):
            fs.rank = i + 1

        total_score = sum(fs.total_score for fs in family_scores)
        budget_allocation: Dict[str, int] = {}
        for fs in family_scores:
            if total_score > 0:
                alloc = int(total_budget * fs.total_score / total_score)
            else:
                alloc = total_budget // len(family_scores)
            budget_allocation[fs.family] = max(1, alloc)

        # 整数截断会少分配配额；按排名补齐余数，保证总预算不被静默缩小。
        remaining = total_budget - sum(budget_allocation.values())
        for fs in family_scores:
            if remaining <= 0:
                break
            budget_allocation[fs.family] += 1
            remaining -= 1

        policy_inputs = {
            "regime": regime,
            "family_counts": dict(pool_family_counts),
            "quota_dict": quota_dict,
            "capacity_status": capacity_status,
            "recent_decay_signals": recent_decay_signals,
            "total_budget": total_budget,
            "cold_start": cold_start,
            "policy_weights": {
                "coverage": self.weights.coverage_weight,
                "regime": self.weights.regime_match_weight,
                "capacity": self.weights.capacity_headroom_weight,
                "decay": self.weights.decay_signal_weight,
            },
        }
        return ResearchPolicyResult(
            ranked_families=family_scores,
            policy_hash=self.weights.content_hash(),
            policy_inputs=policy_inputs,
            budget_allocation=budget_allocation,
        )

    @staticmethod
    def _regime_match(family: str, regime: str) -> float:
        """族在 regime 下的先验权重（0-1）。"""
        priors = {
            "momentum": {MarketRegime.BULL.value: 1.0,
                         MarketRegime.BEAR.value: 0.3,
                         MarketRegime.SIDEWAYS.value: 0.5},
            "value": {MarketRegime.BULL.value: 0.5,
                      MarketRegime.BEAR.value: 1.0,
                      MarketRegime.SIDEWAYS.value: 0.7},
            "volatility": {MarketRegime.BULL.value: 0.6,
                           MarketRegime.BEAR.value: 0.9,
                           MarketRegime.SIDEWAYS.value: 0.8},
            "liquidity": {MarketRegime.BULL.value: 0.7,
                          MarketRegime.BEAR.value: 0.8,
                          MarketRegime.SIDEWAYS.value: 0.6},
        }
        return priors.get(family, {}).get(regime, 0.5)

    @staticmethod
    def get_regime_benchmark(regime: str) -> float:
        """L7 nightly grader 使用的 regime 基准 Sharpe（冻结先验）。"""
        return {
            MarketRegime.BULL.value: 0.8,
            MarketRegime.BEAR.value: -0.3,
            MarketRegime.SIDEWAYS.value: 0.1,
        }.get(regime, 0.0)

    @staticmethod
    def _capacity_score(status: str) -> float:
        """容量状态 → 分数。"""
        return {"healthy": 1.0, "watch": 0.6,
                "decaying": 0.3, "retired": 0.0}.get(status, 0.5)

    @staticmethod
    def _build_reason(coverage_ratio: float, regime: str,
                      capacity: str, has_decay: bool) -> str:
        parts = []
        if coverage_ratio < 0.5:
            parts.append(f"覆盖率 {coverage_ratio:.0%} 空白")
        if regime != "sideways":
            parts.append(f"regime={regime}")
        if capacity != "healthy":
            parts.append(f"容量={capacity}")
        if has_decay:
            parts.append("近期衰减信号")
        return "; ".join(parts) if parts else "常规探索"
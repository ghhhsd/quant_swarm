"""
经济性硬门（v4.1：从 C5.5 shadow 提为主干）。

关键设计：
1. 成本后 Sharpe / 容量档位 / 衰减三件套，从 shadow 提为主干准入硬门。
2. 与 v3.8 把共拥挤从 shadow 提为拒绝完全同构。
3. 进入组合主干的因子必须带一个 "stress_100 后仍 > 0" 的主干级判据。
4. 这个判据在组合构建时被实际读取，而不是只进消融比较。

为什么必须提主干：
- 一个因子从"回测显著"到"实际赚钱"，中间隔着三样东西：
  成本后收益、容量、衰减。这三样全在 shadow，主干读不到。
- 主干在"因子能不能进组合、给它多少权重"时，拿不到
  "它 stress_100 后还剩多少 Sharpe、装多少钱 alpha 就跑掉、
   现在开始衰减了没有"。
- 这正是 v3.8 共拥挤问题的同构复发，但复发在更致命的位置。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Any
import numpy as np

from quant_swarm.main_tier.l1_favor.failure import FailureType
from quant_swarm.main_tier.l1_favor.narrative import Narrative
from quant_swarm.core.cost import (
    CostModel, get_scenario, CostScenarioName, SensitivityAnalyzer,
)
from quant_swarm.core.cost.capacity import CapacityEstimator, CapacityTier
from quant_swarm.core.stats.newey_west import newey_west_t_test
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import ECONOMIC_GATE_EVALUATED

@dataclass
class EconomicGateResult:
    """经济性硬门结果。"""
    passed: bool
    stress_100_sharpe: float
    capacity_tier: str
    capacity_utilization: float
    decay_status: str
    reasons: List[str]
    # 主干判据
    marginal_gain_after_cost: float = 0.0
    capacity_headroom_aum: float = 0.0
    # v5.x：容量利用率 → 连续权重乘数（供生命周期回写，替代硬编码 0.7/0.5）
    capacity_weight_multiplier: float = 1.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "stress_100_sharpe": self.stress_100_sharpe,
            "capacity_tier": self.capacity_tier,
            "capacity_utilization": self.capacity_utilization,
            "decay_status": self.decay_status,
            "reasons": self.reasons,
            "marginal_gain_after_cost": self.marginal_gain_after_cost,
            "capacity_headroom_aum": self.capacity_headroom_aum,
            "capacity_weight_multiplier": self.capacity_weight_multiplier,
        }


class EconomicGate:
    """
    经济性硬门（主干准入）。

    三道硬判据：
    1. stress_100 后净 Sharpe > 0（成本后收益）
    2. 容量档位 != REJECT（容量足够）
    3. 容量利用率 < 0.8（接近上限时降权，即使 alpha 还在）

    用法：
        gate = EconomicGate(thresholds=GLOBAL_THRESHOLDS)
        result = gate.evaluate(
            factor_returns=...,
            gross_returns=...,
            positions=...,
            turnover=...,
            current_aum=1e8,
        )
    """

    def __init__(self,
                 min_stress_sharpe: float = 0.0,
                 max_capacity_utilization: float = 0.8,
                 fdr_alpha: float = 0.10,
                 event_log: Optional[EventLog] = None):
        self.min_stress_sharpe = min_stress_sharpe
        self.max_capacity_utilization = max_capacity_utilization
        self.fdr_alpha = fdr_alpha
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.capacity_estimator = CapacityEstimator(
            min_sharpe_threshold=0.3)
        self.sensitivity = SensitivityAnalyzer()

    def evaluate(self,
                 fid: str,
                 gross_returns: np.ndarray,
                 positions: np.ndarray,
                 turnover: np.ndarray,
                 current_aum: float,
                 narrative: Optional[Narrative] = None) -> EconomicGateResult:
        """执行经济性硬门。"""
        reasons = []

        # 1) 成本后 Sharpe（stress_100）
        base_scenario = get_scenario(CostScenarioName.BASE.value)
        stress_scenario = get_scenario(CostScenarioName.STRESS_100.value)
        base_model = CostModel(base_scenario)
        stress_model = CostModel(stress_scenario)

        base_net = base_model.net_returns(gross_returns, positions, turnover)
        stress_net = stress_model.net_returns(gross_returns, positions, turnover)

        base_sharpe = self._sharpe(base_net)
        stress_100_sharpe = self._sharpe(stress_net)

        # 判据 1：stress_100 后净 Sharpe > 0
        if stress_100_sharpe <= self.min_stress_sharpe:
            reasons.append(
                f"stress_100 net Sharpe {stress_100_sharpe:.3f} <= "
                f"{self.min_stress_sharpe}"
            )

        # 2) 容量档位
        capacity_report = self.capacity_estimator.estimate(base_sharpe)
        if capacity_report.tier == CapacityTier.TIER_REJECT:
            reasons.append(f"容量档位 REJECT: {capacity_report.reason}")

        # 3) 容量利用率（当前 AUM / 最大容量）
        max_capacity = capacity_report.max_capacity_aum
        if max_capacity <= 0:
            capacity_utilization = 1.0
            reasons.append("容量利用率不可计算（最大容量为 0）")
        else:
            capacity_utilization = current_aum / max_capacity
            if capacity_utilization >= self.max_capacity_utilization:
                reasons.append(
                    f"容量利用率 {capacity_utilization:.2f} >= "
                    f"{self.max_capacity_utilization}"
                    f"（alpha 还在但容量已满）"
                )

        # 4) NW 检验（成本后收益是否统计显著）
        nw_result = newey_west_t_test(stress_net, np.zeros_like(stress_net))
        if nw_result.p_value > self.fdr_alpha:
            reasons.append(
                f"NW p 值 {nw_result.p_value:.4f} > {self.fdr_alpha}"
            )

        passed = len(reasons) == 0
        capacity_headroom = max(0.0, max_capacity - current_aum)

        # v5.x：容量利用率 → 连续权重乘数（线性衰减：利用率 0→1.0，
        # 接近上限时降权，与"alpha 还在但容量已满"的降权语义一致）。
        # 利用率 < 0.5 满权；0.5~0.9 线性衰减到 0.5；>0.9 快速衰减到 0。
        cap_weight = 1.0
        if capacity_utilization > 0.5:
            if capacity_utilization >= 0.9:
                cap_weight = max(0.0, 1.0 - (capacity_utilization - 0.9) * 10)
            else:
                cap_weight = 1.0 - (capacity_utilization - 0.5) * 1.25
            cap_weight = max(0.0, min(1.0, cap_weight))

        result = EconomicGateResult(
            passed=passed,
            stress_100_sharpe=stress_100_sharpe,
            capacity_tier=capacity_report.tier.value,
            capacity_utilization=capacity_utilization,
            decay_status="healthy",  # 衰减状态由 CapacityDecayMonitor 提供
            reasons=reasons,
            marginal_gain_after_cost=stress_100_sharpe - base_sharpe,
            capacity_headroom_aum=capacity_headroom,
            capacity_weight_multiplier=cap_weight,
        )

        self.event_log.append(ECONOMIC_GATE_EVALUATED, {
            "fid": fid,
            "passed": passed,
            "stress_100_sharpe": stress_100_sharpe,
            "capacity_tier": capacity_report.tier.value,
            "capacity_utilization": capacity_utilization,
            "reasons": reasons,
        })
        return result

    @staticmethod
    def _sharpe(returns: np.ndarray) -> float:
        if len(returns) < 2 or np.std(returns) < 1e-9:
            return 0.0
        return float(np.mean(returns) / np.std(returns) * np.sqrt(252))
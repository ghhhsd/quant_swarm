"""
C5.5 门面：三档成本 + 容量档位 + shadow mode。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
import numpy as np

from quant_swarm.candidate_tier.c5_5_economic.cost_scenarios import (
    get_scenario, CostScenarioName,
)
from quant_swarm.candidate_tier.c5_5_economic.capacity import (
    CapacityEstimator, CapacityReport, CapacityTier,
)
from quant_swarm.core.backtest import FactorEvaluator, PanelData
from quant_swarm.core.cost import CostModel, get_scenario as _get_scenario
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import ECONOMIC_SHADOW_DECISION, ECONOMIC_SHADOW_SUMMARY

@dataclass
class ScenarioSharpe:
    scenario_name: str
    gross_sharpe: float
    net_sharpe: float
    total_cost: float
    turnover_mean: float

    def to_dict(self):
        return {
            "scenario_name": self.scenario_name,
            "gross_sharpe": self.gross_sharpe,
            "net_sharpe": self.net_sharpe,
            "total_cost": self.total_cost,
            "turnover_mean": self.turnover_mean,
        }


@dataclass
class EconomicDecision:
    fid: str
    scenario_sharpes: Dict[str, ScenarioSharpe]
    capacity_report: CapacityReport
    passed: bool
    reasons: List[str]
    shadow: bool = True
    residual_optimism_note: str = (
        "成本模型是对回测乐观的一阶修正，不消除残余偏差。"
        "若 stress_100 下 Sharpe 转负，说明 base 的乐观不可接受。"
    )

    def to_dict(self):
        return {
            "fid": self.fid,
            "scenario_sharpes": {
                k: v.to_dict() for k, v in self.scenario_sharpes.items()
            },
            "capacity_report": self.capacity_report.to_dict(),
            "passed": self.passed,
            "reasons": self.reasons,
            "shadow": self.shadow,
            "residual_optimism_note": self.residual_optimism_note,
        }


class EconomicGate:
    """C5.5 实盘经济性门（shadow mode）。"""

    def __init__(self, panel: PanelData,
                 min_stress_sharpe: float = 0.1,
                 min_sharpe_threshold: float = 0.3,
                 event_log: Optional[EventLog] = None):
        self.panel = panel
        self.min_stress_sharpe = min_stress_sharpe
        self.capacity_estimator = CapacityEstimator(
            min_sharpe_threshold=min_sharpe_threshold)
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.evaluator = FactorEvaluator(panel)

    def _compute_returns(self, code: str) -> Tuple[np.ndarray, np.ndarray]:
        fv = np.nan_to_num(self.evaluator.evaluate(code), nan=0.0)
        z = _cross_zscore(fv)
        positions = np.where(z > 1.0, 1.0, np.where(z < -1.0, -1.0, 0.0))
        positions = positions / np.maximum(
            np.abs(positions).sum(axis=1, keepdims=True), 1)

        returns = self.panel.get("returns")
        # v5.12 续：真实数据稀疏上市，returns 早期行含 NaN；
        # 用 nansum 把"未上市资产"(returns NaN)当作跳过，避免 0*NaN=NaN 污染。
        gross = np.nansum(positions[:-1] * returns[1:], axis=1)
        turnover = np.abs(np.diff(positions, axis=0)).sum(axis=1)
        return gross, turnover

    def _scenario_sharpe(self, code: str, scenario_name: str,
                         gross: np.ndarray,
                         turnover: np.ndarray) -> ScenarioSharpe:
        sc = _get_scenario(scenario_name)
        tc = (sc.commission_bps + sc.spread_bps) / 1e4
        impact = (sc.impact_coef * sc.impact_stress
                  * np.sqrt(np.abs(turnover)) / 1e4)
        cost_per_unit = tc + impact
        cost = np.abs(turnover) * cost_per_unit
        net = gross - cost

        gross_sharpe = float(np.nanmean(gross) / (np.nanstd(gross) + 1e-9) * np.sqrt(252))
        net_sharpe = float(np.nanmean(net) / (np.nanstd(net) + 1e-9) * np.sqrt(252))

        return ScenarioSharpe(
            scenario_name=scenario_name,
            gross_sharpe=gross_sharpe,
            net_sharpe=net_sharpe,
            total_cost=float(np.sum(cost)),
            turnover_mean=float(np.mean(turnover)),
        )

    def evaluate(self, fid: str, code: str) -> EconomicDecision:
        gross, turnover = self._compute_returns(code)

        scenario_sharpes: Dict[str, ScenarioSharpe] = {}
        for name in [CostScenarioName.BASE.value,
                     CostScenarioName.STRESS_50.value,
                     CostScenarioName.STRESS_100.value]:
            scenario_sharpes[name] = self._scenario_sharpe(
                code, name, gross, turnover)

        base_net_sharpe = scenario_sharpes[CostScenarioName.BASE.value].net_sharpe
        capacity_report = self.capacity_estimator.estimate(base_net_sharpe)

        reasons = []
        stress_100 = scenario_sharpes[CostScenarioName.STRESS_100.value].net_sharpe
        if stress_100 < self.min_stress_sharpe:
            reasons.append(
                f"stress_100 net Sharpe {stress_100:.3f} < {self.min_stress_sharpe}"
            )
        if capacity_report.tier == CapacityTier.TIER_REJECT:
            reasons.append(f"容量档位 REJECT: {capacity_report.reason}")

        passed = len(reasons) == 0

        decision = EconomicDecision(
            fid=fid,
            scenario_sharpes=scenario_sharpes,
            capacity_report=capacity_report,
            passed=passed,
            reasons=reasons,
            shadow=True,
        )
        self.event_log.append(ECONOMIC_SHADOW_DECISION, decision.to_dict())
        return decision

    def shadow_summary(self, decisions: List[EconomicDecision]) -> Dict:
        n_total = len(decisions)
        n_passed = sum(1 for d in decisions if d.passed)
        tier_counts: Dict[str, int] = {}
        for d in decisions:
            t = d.capacity_report.tier.value
            tier_counts[t] = tier_counts.get(t, 0) + 1

        summary = {
            "n_total": n_total,
            "n_passed": n_passed,
            "pass_rate": n_passed / n_total if n_total else 0.0,
            "tier_breakdown": tier_counts,
            "mean_stress_100_sharpe": float(np.mean([
                d.scenario_sharpes[CostScenarioName.STRESS_100.value].net_sharpe
                for d in decisions
            ])) if decisions else 0.0,
        }
        self.event_log.append(ECONOMIC_SHADOW_SUMMARY, summary)
        return summary


def _cross_zscore(x: np.ndarray) -> np.ndarray:
    m = np.nanmean(x, axis=1, keepdims=True)
    s = np.nanstd(x, axis=1, keepdims=True)
    return (x - m) / (s + 1e-9)
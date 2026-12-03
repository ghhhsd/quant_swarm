"""
门控决策数据结构（v3.5：加分层回测字段）。
"""
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any
from quant_swarm.main_tier.l1_favor.failure import FailureType


@dataclass
class StatisticalResult:
    mean_oos_sharpe: float
    sharpe_std: float
    sharpe_sign_stable: bool
    dsr: float
    p_value: float
    fdr_passed: bool
    n_trials: int
    reasons: List[str] = field(default_factory=list)

    def to_dict(self):
        return {
            "mean_oos_sharpe": self.mean_oos_sharpe,
            "sharpe_std": self.sharpe_std,
            "sharpe_sign_stable": self.sharpe_sign_stable,
            "dsr": self.dsr,
            "p_value": self.p_value,
            "fdr_passed": self.fdr_passed,
            "n_trials": self.n_trials,
            "reasons": self.reasons,
        }


@dataclass
class MarginalResult:
    base_sharpe: float
    new_sharpe: float
    marginal_gain: float
    threshold: float
    passed: bool
    reason: str

    def to_dict(self):
        return {
            "base_sharpe": self.base_sharpe,
            "new_sharpe": self.new_sharpe,
            "marginal_gain": self.marginal_gain,
            "threshold": self.threshold,
            "passed": self.passed,
            "reason": self.reason,
        }


@dataclass
class ConsistencyResult:
    consistent: bool
    direction_match: bool
    decay_match: bool
    condition_match: bool
    reasons: List[str]
    factor_returns_corr: float

    def to_dict(self):
        return {
            "consistent": self.consistent,
            "direction_match": self.direction_match,
            "decay_match": self.decay_match,
            "condition_match": self.condition_match,
            "reasons": self.reasons,
            "factor_returns_corr": self.factor_returns_corr,
        }


@dataclass
class GateDecision:
    admitted: bool
    fid: str
    failure_stage: Optional[str] = None
    failure_type: Optional[FailureType] = None
    downstream_action: Optional[str] = None
    reasons: List[str] = field(default_factory=list)
    statistical: Optional[Dict[str, Any]] = None
    marginal: Optional[Dict[str, Any]] = None
    consistency: Optional[Dict[str, Any]] = None
    layered_backtest: Optional[Dict[str, Any]] = None  # v3.5 新增
    economic: Optional[Dict[str, Any]] = None          # v4.1 经济性硬门
    diversity: Optional[Dict[str, Any]] = None         # v5.x 入库侧防冗余门
    # v5.6：冷启动首批 N=0 时，多重检验校正无法生效，
    # 放行必须强制人工复核，不能悄悄当"统计门已过"。
    needs_manual_review: bool = False
    cold_start: bool = False

    def to_dict(self):
        return {
            "admitted": self.admitted,
            "fid": self.fid,
            "failure_stage": self.failure_stage,
            "failure_type": (self.failure_type.value
                             if self.failure_type else None),
            "downstream_action": self.downstream_action,
            "reasons": self.reasons,
            "statistical": self.statistical,
            "marginal": self.marginal,
            "consistency": self.consistency,
            "layered_backtest": self.layered_backtest,
            "economic": self.economic,
            "diversity": self.diversity,
            "needs_manual_review": self.needs_manual_review,
            "cold_start": self.cold_start,
        }
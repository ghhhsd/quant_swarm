"""
组合结果数据结构。
"""
from dataclasses import dataclass, field
from typing import List, Optional, Dict
import numpy as np


@dataclass
class PortfolioResult:
    """单批次组合结果。"""
    batch_id: str
    n_factors: int
    weighting: str
    positions: np.ndarray
    gross_returns: np.ndarray
    net_returns: np.ndarray
    combined_turnover: np.ndarray
    sum_single_turnover: np.ndarray
    offset_ratio: float
    total_cost: float
    gross_sharpe: float
    net_sharpe: float
    max_drawdown: float
    total_return: float
    n_obs: int

    def to_dict(self):
        return {
            "batch_id": self.batch_id,
            "n_factors": self.n_factors,
            "weighting": self.weighting,
            "total_cost": self.total_cost,
            "gross_sharpe": self.gross_sharpe,
            "net_sharpe": self.net_sharpe,
            "max_drawdown": self.max_drawdown,
            "total_return": self.total_return,
            "n_obs": self.n_obs,
            "offset_ratio": self.offset_ratio,
        }


@dataclass
class BatchPortfolioSummary:
    """跨批次组合汇总。"""
    results: List[PortfolioResult]
    n_batches: int

    def to_dict(self):
        return {
            "n_batches": self.n_batches,
            "results": [r.to_dict() for r in self.results],
        }

    def mean_net_sharpe(self) -> float:
        sharpes = [r.net_sharpe for r in self.results]
        return float(np.mean(sharpes)) if sharpes else 0.0

    def std_net_sharpe(self) -> float:
        sharpes = [r.net_sharpe for r in self.results]
        return float(np.std(sharpes)) if sharpes else 0.0
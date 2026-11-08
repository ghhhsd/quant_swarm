"""
多样性约束。
"""
from dataclasses import dataclass
from typing import List, Optional, Dict
import re
import numpy as np

from main_tier.l3_evolution.factor import Factor


@dataclass
class DiversityVerdict:
    ok: bool
    reason: str
    constraint: str


class DiversityChecker:
    """入池多样性检查。"""

    def __init__(self,
                 min_structural_distance: float = 0.30,
                 max_return_correlation: float = 0.85,
                 family_quota: Optional[Dict[str, int]] = None):
        self.min_structural_distance = min_structural_distance
        self.max_return_correlation = max_return_correlation
        self.family_quota = family_quota or {
            "momentum": 12, "value": 12, "volatility": 12,
            "liquidity": 7, "other": 7,
        }

    @staticmethod
    def structural_distance(code_a: str, code_b: str) -> float:
        ta = set(re.findall(r"[a-zA-Z_]+|\d+", code_a))
        tb = set(re.findall(r"[a-zA-Z_]+|\d+", code_b))
        if not ta or not tb:
            return 1.0
        return 1.0 - len(ta & tb) / len(ta | tb)

    @staticmethod
    def return_correlation(returns_a: np.ndarray,
                           returns_b: np.ndarray) -> float:
        if len(returns_a) != len(returns_b) or len(returns_a) < 2:
            return 0.0
        a = np.asarray(returns_a, dtype=float)
        b = np.asarray(returns_b, dtype=float)
        if np.std(a) < 1e-9 or np.std(b) < 1e-9:
            return 0.0
        return float(np.corrcoef(a, b)[0, 1])

    def check(self, candidate: Factor,
              pool_factors: List[Factor],
              candidate_returns: Optional[np.ndarray] = None,
              pool_returns: Optional[Dict[str, np.ndarray]] = None
              ) -> DiversityVerdict:
        if pool_factors:
            min_dist = 1.0
            nearest = None
            for ex in pool_factors:
                d = self.structural_distance(candidate.code, ex.code)
                if d < min_dist:
                    min_dist = d
                    nearest = ex
            if min_dist < self.min_structural_distance:
                if (candidate.sharpe or 0) <= (nearest.sharpe or 0) * 1.3:
                    return DiversityVerdict(
                        False,
                        f"与 {nearest.fid} 结构距离 {min_dist:.2f} "
                        f"< {self.min_structural_distance}",
                        "structural",
                    )

        if candidate_returns is not None and pool_returns:
            for fid, rets in pool_returns.items():
                corr = self.return_correlation(candidate_returns, rets)
                if abs(corr) > self.max_return_correlation:
                    return DiversityVerdict(
                        False,
                        f"与 {fid} 收益相关性 {corr:.2f} "
                        f"> {self.max_return_correlation}",
                        "correlation",
                    )

        return DiversityVerdict(True, "ok", "none")
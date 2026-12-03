"""
L3 门面：组合演化树 + 精英池 + 多样性 + 拥挤度 + 演化操作。
"""
from typing import List, Optional, Dict
import numpy as np
import polars as pl

from quant_swarm.main_tier.l3_evolution.factor import Factor
from quant_swarm.main_tier.l3_evolution.tree import EvolutionTree
from quant_swarm.main_tier.l3_evolution.elite_pool import ElitePool, DEFAULT_FAMILY_QUOTA
from quant_swarm.main_tier.l3_evolution.diversity import DiversityChecker, DiversityVerdict
from quant_swarm.main_tier.l3_evolution.crowding import CrowdingChecker, CrowdingReport
from quant_swarm.main_tier.l3_evolution.evolution import EvolutionOperator
from quant_swarm.core.backtest import PanelData
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import ADMIT_REJECTED, EXPLORATION_UPDATED

class EvolutionEngine:
    """L3 门面。"""

    def __init__(self,
                 max_pool_size: int = 50,
                 min_structural_distance: float = 0.30,
                 max_return_correlation: float = 0.85,
                 max_internal_overlap: float = 0.70,
                 exploration_ratio: float = 0.20,
                 family_quota: Optional[Dict[str, int]] = None,
                 event_log: Optional[EventLog] = None,
                 seed: int = 42):
        log = event_log or GLOBAL_EVENT_LOG
        self.tree = EvolutionTree(log)
        self.pool = ElitePool(
            tree=self.tree, max_size=max_pool_size,
            family_quota=family_quota or dict(DEFAULT_FAMILY_QUOTA),
            event_log=log,
        )
        self.diversity = DiversityChecker(
            min_structural_distance=min_structural_distance,
            max_return_correlation=max_return_correlation,
            family_quota=family_quota or dict(DEFAULT_FAMILY_QUOTA),
        )
        self.crowding = CrowdingChecker(
            max_internal_overlap=max_internal_overlap,
        )
        import random
        self.evolution = EvolutionOperator(
            tree=self.tree, pool=self.pool,
            exploration_ratio=exploration_ratio,
            rng=random.Random(seed),
        )
        self.event_log = log

    def propose(self, n: int) -> List[Factor]:
        return self.evolution.propose(n)

    def admit(self, factor: Factor,
              panel: Optional[PanelData] = None,
              factor_returns: Optional[np.ndarray] = None,
              pool_returns: Optional[Dict[str, np.ndarray]] = None,
              check_crowding: bool = True) -> bool:
        if not factor.is_evaluated():
            self.event_log.append(ADMIT_REJECTED, {
                "fid": factor.fid, "reason": "not_evaluated",
            })
            return False

        dv = self.diversity.check(
            candidate=factor,
            pool_factors=self.pool.all_factors(),
            candidate_returns=factor_returns,
            pool_returns=pool_returns,
        )
        if not dv.ok:
            self.event_log.append(ADMIT_REJECTED, {
                "fid": factor.fid, "reason": f"diversity:{dv.constraint}",
                "detail": dv.reason,
            })
            return False

        if check_crowding and panel is not None:
            current_factors = self.pool.all_factors()
            test_set = current_factors + [factor]
            report = self.crowding.evaluate(panel, test_set)
            if report.flagged:
                self.event_log.append(ADMIT_REJECTED, {
                    "fid": factor.fid, "reason": "crowding",
                    "detail": report.reason,
                    "external_proxy": report.external_proxy,
                })
                return False

        return self.pool.admit(factor)

    def pareto_front(self) -> List[Factor]:
        return self.pool.pareto_front()

    def update_exploration(self, ratio: float) -> None:
        self.evolution.exploration_ratio = max(0.05, min(0.50, ratio))
        self.event_log.append(EXPLORATION_UPDATED, {
            "ratio": self.evolution.exploration_ratio,
        })

    def verify_integrity(self) -> List[str]:
        return self.tree.verify_integrity()

    def stats(self) -> Dict:
        return {
            "tree_size": self.tree.size(),
            "pool_size": self.pool.size(),
            "family_breakdown": self.pool.family_breakdown(),
            "front_size": len(self.pareto_front()),
            "exploration_ratio": self.evolution.exploration_ratio,
        }
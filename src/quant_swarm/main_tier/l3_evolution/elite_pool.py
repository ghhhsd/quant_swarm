"""
精英池（可增可减，Pareto）。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
from quant_swarm.main_tier.l3_evolution.factor import Factor
from quant_swarm.main_tier.l3_evolution.tree import EvolutionTree
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import ELITE_ADMITTED, ELITE_EVICTED

DEFAULT_FAMILY_QUOTA: Dict[str, int] = {
    "momentum": 12, "value": 12, "volatility": 12,
    "liquidity": 7, "other": 7,
}


class ElitePool:
    """精英池。"""

    def __init__(self, tree: EvolutionTree,
                 max_size: int = 50,
                 family_quota: Optional[Dict[str, int]] = None,
                 event_log: Optional[EventLog] = None):
        self.tree = tree
        self.max_size = max_size
        self.family_quota = family_quota or dict(DEFAULT_FAMILY_QUOTA)
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.factors: Dict[str, Factor] = {}
        self.family_counts: Dict[str, int] = {}

    def admit(self, factor: Factor) -> bool:
        if factor.fid not in self.tree.nodes:
            return False
        if not factor.is_evaluated():
            return False
        if factor.fid in self.factors:
            self.factors[factor.fid] = factor
            return True

        family = factor.family
        quota = self.family_quota.get(family, self.family_quota.get("other", 10))
        if self.family_counts.get(family, 0) >= quota:
            if not self._evict_weakest_in_family(family, factor):
                return False

        if len(self.factors) >= self.max_size:
            if not self._evict_globally_weakest(factor):
                return False

        self.factors[factor.fid] = factor
        self.family_counts[family] = self.family_counts.get(family, 0) + 1
        self.event_log.append(ELITE_ADMITTED, {
            "fid": factor.fid, "family": family,
            "sharpe": factor.sharpe, "marginal_gain": factor.marginal_gain,
            "pool_size": len(self.factors),
        })
        return True

    def _evict_weakest_in_family(self, family: str,
                                 newcomer: Factor) -> bool:
        same_family = [f for f in self.factors.values() if f.family == family]
        if not same_family:
            return False
        weakest = min(same_family,
                      key=lambda f: (f.sharpe or 0) + (f.marginal_gain or 0))
        if (newcomer.sharpe or 0) + (newcomer.marginal_gain or 0) <= \
           (weakest.sharpe or 0) + (weakest.marginal_gain or 0):
            return False
        self._remove(weakest.fid, "family_quota_evict")
        return True

    def _evict_globally_weakest(self, newcomer: Factor) -> bool:
        if not self.factors:
            return True
        weakest = min(self.factors.values(),
                      key=lambda f: (f.sharpe or 0) + (f.marginal_gain or 0))
        if (newcomer.sharpe or 0) + (newcomer.marginal_gain or 0) <= \
           (weakest.sharpe or 0) + (weakest.marginal_gain or 0):
            return False
        self._remove(weakest.fid, "global_evict")
        return True

    def _remove(self, fid: str, reason: str) -> None:
        f = self.factors.pop(fid, None)
        if f:
            self.family_counts[f.family] = max(
                0, self.family_counts.get(f.family, 0) - 1)
            self.event_log.append(ELITE_EVICTED, {
                "fid": fid, "family": f.family, "reason": reason,
            })

    def pareto_front(self) -> List[Factor]:
        evaluated = [f for f in self.factors.values() if f.is_evaluated()]
        if not evaluated:
            return []
        front = []
        for a in evaluated:
            dominated = False
            for b in evaluated:
                if a.fid == b.fid:
                    continue
                if (b.sharpe >= a.sharpe
                    and b.marginal_gain >= a.marginal_gain
                    and b.ast_depth <= a.ast_depth
                    and (b.sharpe > a.sharpe
                         or b.marginal_gain > a.marginal_gain
                         or b.ast_depth < a.ast_depth)):
                    dominated = True
                    break
            if not dominated:
                front.append(a)
        return front

    def size(self) -> int:
        return len(self.factors)

    def get(self, fid: str) -> Optional[Factor]:
        return self.factors.get(fid)

    def all_factors(self) -> List[Factor]:
        return list(self.factors.values())

    def family_breakdown(self) -> Dict[str, int]:
        return dict(self.family_counts)
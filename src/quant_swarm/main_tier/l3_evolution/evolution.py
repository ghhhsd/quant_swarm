"""
演化操作：突变 / 交叉 / 探索配额。
"""
import random
import re
from typing import List, Optional
from quant_swarm.main_tier.l3_evolution.factor import Factor
from quant_swarm.main_tier.l3_evolution.elite_pool import ElitePool
from quant_swarm.main_tier.l3_evolution.tree import EvolutionTree


class EvolutionOperator:
    """演化操作器。"""

    def __init__(self, tree: EvolutionTree, pool: ElitePool,
                 exploration_ratio: float = 0.20,
                 rng: Optional[random.Random] = None):
        self.tree = tree
        self.pool = pool
        self.exploration_ratio = exploration_ratio
        self.rng = rng or random.Random(42)
        self._counter = 0

    def _next_fid(self, family: str) -> str:
        self._counter += 1
        return f"f_{family}_{self._counter:05d}"

    def mutate(self, base: Factor) -> Factor:
        new_code = re.sub(
            r"\b(5|10|20|60)\b",
            lambda m: str(int(m.group(1)) + self.rng.choice([-5, 5, 10])),
            base.code,
        )
        if new_code == base.code:
            new_code = base.code + " * 1.0"
        fid = self._next_fid(base.family)
        new_factor = Factor(
            fid=fid, family=base.family, code=new_code,
            ast_depth=base.ast_depth, parent_fids=(base.fid,),
        )
        self.tree.add(new_factor)
        return new_factor

    def crossover(self, a: Factor, b: Factor) -> Factor:
        new_code = f"({a.code}) + ({b.code})"
        fid = self._next_fid(a.family)
        new_factor = Factor(
            fid=fid, family=a.family, code=new_code,
            ast_depth=max(a.ast_depth, b.ast_depth) + 1,
            parent_fids=(a.fid, b.fid),
        )
        self.tree.add(new_factor)
        return new_factor

    def explore(self) -> Factor:
        all_factors = self.pool.all_factors()
        if not all_factors:
            fid = self._next_fid("other")
            f = Factor(fid=fid, family="other",
                       code="ts_mean(returns, 10)", ast_depth=2)
            self.tree.add(f)
            return f
        base = self.rng.choice(all_factors)
        perturbations = [
            " * zscore(ts_std(returns, 20))",
            " - ts_mean(turnover, 10)",
            " + rank(1.0 / pe_ratio)",
        ]
        perturb = self.rng.choice(perturbations)
        new_code = base.code + perturb
        fid = self._next_fid(base.family)
        f = Factor(fid=fid, family=base.family, code=new_code,
                   ast_depth=base.ast_depth + 2, parent_fids=(base.fid,))
        self.tree.add(f)
        return f

    def propose(self, n: int) -> List[Factor]:
        front = self.pool.pareto_front()
        if not front:
            front = self.pool.all_factors()

        n_explore = max(1, int(n * self.exploration_ratio)) if n > 1 else 0
        n_exploit = n - n_explore

        candidates: List[Factor] = []

        for _ in range(n_exploit):
            if not front:
                candidates.append(self.explore())
                continue
            if len(front) >= 2 and self.rng.random() < 0.5:
                a, b = self.rng.sample(front, 2)
                candidates.append(self.crossover(a, b))
            else:
                base = self.rng.choice(front)
                candidates.append(self.mutate(base))

        for _ in range(n_explore):
            candidates.append(self.explore())

        return candidates
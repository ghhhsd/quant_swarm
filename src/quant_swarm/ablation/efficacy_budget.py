"""
功效预算声明（v3.1 修正②）。
"""
from dataclasses import dataclass, asdict
from enum import Enum
from typing import Dict, List, Optional, Any
import hashlib
import json
import time

from core.event_log import EventLog, GLOBAL_EVENT_LOG


class EffectSize(str, Enum):
    LARGE = "large"
    MEDIUM = "medium"
    SMALL = "small"


class MarketRegime(str, Enum):
    BULL = "bull"
    BEAR = "bear"
    SIDEWAYS = "sideways"


def classify_effect_size(mde: float) -> EffectSize:
    if mde >= 0.15:
        return EffectSize.LARGE
    elif mde >= 0.05:
        return EffectSize.MEDIUM
    else:
        return EffectSize.SMALL


@dataclass(frozen=True)
class EfficacyBudget:
    """功效预算（事前声明）。"""
    layer: str
    mde: float
    power: float = 0.80
    alpha: float = 0.05
    n_obs_per_batch: int = 252
    n_batches_min: int = 8
    market_regimes: tuple = (
        MarketRegime.BULL.value,
        MarketRegime.BEAR.value,
        MarketRegime.SIDEWAYS.value,
    )
    note: str = ""
    effect_size: str = ""

    def __post_init__(self):
        if not self.effect_size:
            object.__setattr__(
                self, "effect_size",
                classify_effect_size(self.mde).value,
            )
        if self.mde <= 0:
            raise ValueError(f"mde 必须 > 0，实际 {self.mde}")
        if not (0 < self.power < 1):
            raise ValueError(f"power 必须在 (0,1)，实际 {self.power}")
        if not (0 < self.alpha < 1):
            raise ValueError(f"alpha 必须在 (0,1)，实际 {self.alpha}")
        if self.n_obs_per_batch < 10:
            raise ValueError(f"n_obs_per_batch 太小: {self.n_obs_per_batch}")
        if self.n_batches_min < 1:
            raise ValueError("n_batches_min 必须 >= 1")
        if len(self.market_regimes) < 3:
            raise ValueError("market_regimes 必须至少含 bull/bear/sideways")

    def required_batches(self) -> int:
        import numpy as np
        from scipy import stats as scipy_stats
        z_alpha = scipy_stats.norm.ppf(1 - self.alpha / 2)
        z_beta = scipy_stats.norm.ppf(self.power)
        n_per_group = 2 * (z_alpha + z_beta) ** 2 / (self.mde ** 2)
        return max(1, int(np.ceil(n_per_group / self.n_obs_per_batch)))

    def is_feasible(self, available_batches: int) -> bool:
        return available_batches >= max(self.n_batches_min,
                                        self.required_batches())

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["market_regimes"] = list(self.market_regimes)
        return d


@dataclass
class CommittedBudget:
    """已 commit 的功效预算。"""
    budget: EfficacyBudget
    commit_hash: str
    declared_at: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "budget": self.budget.to_dict(),
            "commit_hash": self.commit_hash,
            "declared_at": self.declared_at,
        }


class BudgetViolation(Exception):
    """运行期试图修改已 commit 的功效预算。"""
    pass


class EfficacyBudgetRegistry:
    """功效预算注册表。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._committed: Dict[str, CommittedBudget] = {}

    def declare(self, budget: EfficacyBudget) -> CommittedBudget:
        if budget.layer in self._committed:
            raise BudgetViolation(
                f"层 {budget.layer} 的功效预算已声明，禁止二次声明"
            )
        payload = json.dumps(budget.to_dict(), sort_keys=True,
                             ensure_ascii=False)
        commit_hash = hashlib.sha256(payload.encode()).hexdigest()
        committed = CommittedBudget(
            budget=budget,
            commit_hash=commit_hash,
            declared_at=time.time(),
        )
        self._committed[budget.layer] = committed
        self.event_log.append("efficacy_budget_declared", committed.to_dict())
        return committed

    def get(self, layer: str) -> CommittedBudget:
        if layer not in self._committed:
            raise BudgetViolation(f"层 {layer} 尚未声明功效预算")
        return self._committed[layer]

    def get_all(self) -> Dict[str, CommittedBudget]:
        return dict(self._committed)

    def is_declared(self, layer: str) -> bool:
        return layer in self._committed
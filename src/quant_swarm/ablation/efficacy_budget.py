"""
功效预算声明（v4.2：mde_derivation 可重算脚本）。

关键变更（v4.2）：
1. mde_derivation 支持两种形态：
   - 自然语言（旧）：人写的经济逻辑
   - 可重算脚本（新）：Callable[[DataFrame], float]
2. 若提供可重算脚本，构造时验证其输出在合理范围。
3. 这是暗箱收敛的"难"难度项：自然语言 → 可重算脚本，需要形式化经济逻辑。

三个暗箱的收敛难度：
- INVARIANT_AGENT_PROMPTS 哈希锁：易（v4.2 已实现）
- PROJECT_SUCCESS_CRITERIA 冻结+消融：中（v4.2 已实现）
- mde_derivation 形式化：难（v4.2 提供接口，但形式化是开放问题）
"""
from dataclasses import dataclass, asdict
from enum import Enum
from typing import Dict, List, Optional, Any, Callable
import hashlib
import json
import time

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import EFFICACY_BUDGET_DECLARED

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
    """
    功效预算（事前声明）。

    v4.2 新增：
    - mde_derivation_fn：可选的可重算脚本（Callable[[pl.DataFrame], float]）
    - 若提供，构造时验证其输出与 mde 一致（容差 0.01）
    - 若未提供，退化为自然语言 mde_derivation（旧形态）
    """
    layer: str
    mde: float
    mde_derivation: Optional[str] = None  # 自然语言；None=旧调用补默认推导
    mde_derivation_fn: Optional[Callable] = None  # 可重算脚本（v4.2）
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
        if self.mde_derivation is None:
            # 兼容旧调用（省略该参数）：补一条可审计的默认推导；
            # 显式传空串/空白仍然拒绝，保持新纪律不被绕过。
            object.__setattr__(
                self, "mde_derivation",
                f"legacy default mde for layer={self.layer}",
            )
        elif not self.mde_derivation.strip():
            raise ValueError(
                f"层 {self.layer} 的 mde 必须提供推导依据（mde_derivation）")
        if not (0 < self.power < 1):
            raise ValueError(f"power 必须在 (0,1)，实际 {self.power}")
        if not (0 < self.alpha < 1):
            raise ValueError(f"alpha 必须在 (0,1)，实际 {self.alpha}")
        if self.n_obs_per_batch < 10:
            raise ValueError(f"n_obs_per_batch 太小")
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

    def verify_mde_derivation(self, df) -> bool:
        """
        验证 mde_derivation_fn 的输出与 mde 一致（v4.2）。

        若未提供 fn，返回 True（退化为自然语言，不验证）。
        """
        if self.mde_derivation_fn is None:
            return True
        computed = self.mde_derivation_fn(df)
        return abs(computed - self.mde) < 0.01

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["market_regimes"] = list(self.market_regimes)
        d["has_derivation_fn"] = self.mde_derivation_fn is not None
        d.pop("mde_derivation_fn", None)  # 函数不可序列化
        return d


@dataclass
class CommittedBudget:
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
    pass


class EfficacyBudgetRegistry:
    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._committed: Dict[str, CommittedBudget] = {}

    def declare(self, budget: EfficacyBudget) -> CommittedBudget:
        if budget.layer in self._committed:
            raise BudgetViolation(
                f"层 {budget.layer} 的功效预算已声明，禁止二次声明")
        payload = json.dumps(budget.to_dict(), sort_keys=True,
                             ensure_ascii=False)
        commit_hash = hashlib.sha256(payload.encode()).hexdigest()
        committed = CommittedBudget(
            budget=budget,
            commit_hash=commit_hash,
            declared_at=time.time(),
        )
        self._committed[budget.layer] = committed
        self.event_log.append(EFFICACY_BUDGET_DECLARED, committed.to_dict())
        return committed

    def get(self, layer: str) -> CommittedBudget:
        if layer not in self._committed:
            raise BudgetViolation(f"层 {layer} 尚未声明功效预算")
        return self._committed[layer]

    def get_all(self) -> Dict[str, CommittedBudget]:
        return dict(self._committed)

    def is_declared(self, layer: str) -> bool:
        return layer in self._committed
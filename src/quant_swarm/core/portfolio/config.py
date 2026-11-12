"""
组合配置（v3.5 加约束字段 + v3.6 加 ICIR 加权）。

关键设计：
1. 加权规则显式声明（equal / ic_weighted / icir_weighted / risk_parity）。
2. 成本场景显式声明（base / stress_50 / stress_100）。
3. frozen=True，开/关必须用同一配置。
4. IC 加权用 OOS 窗口前的 IC（无未来信息）。
5. v3.5：组合约束（单票上限 + 换手上限）。
"""
from dataclasses import dataclass, asdict
from enum import Enum
from typing import Dict


class WeightingScheme(str, Enum):
    """加权规则（v3.6：加 ICIR）。"""
    EQUAL = "equal"
    IC_WEIGHTED = "ic_weighted"
    ICIR_WEIGHTED = "icir_weighted"
    RISK_PARITY = "risk_parity"


@dataclass(frozen=True)
class PortfolioConfig:
    """
    组合配置（冻结）。

    - weighting：加权规则
    - cost_scenario：成本场景名
    - ic_window：IC 加权的滚动窗口
    - long_threshold / short_threshold：多空阈值
    - max_single_position：单票上限（v3.5）
    - max_turnover_per_rebalance：单次调仓换手上限（v3.5）
    - constraint_iterations：约束优化迭代次数（v3.5）
    """
    weighting: str = WeightingScheme.EQUAL.value
    cost_scenario: str = "base"
    ic_window: int = 60
    long_threshold: float = 1.0
    short_threshold: float = -1.0
    # v3.5 约束
    max_single_position: float = 0.05
    max_turnover_per_rebalance: float = 0.30
    constraint_iterations: int = 10

    def __post_init__(self):
        if self.weighting not in [w.value for w in WeightingScheme]:
            raise ValueError(f"未知加权规则: {self.weighting}")
        if self.ic_window < 1:
            raise ValueError(f"ic_window 必须 >= 1")
        if self.long_threshold <= self.short_threshold:
            raise ValueError(
                f"long_threshold ({self.long_threshold}) 必须 > "
                f"short_threshold ({self.short_threshold})"
            )
        if not (0 < self.max_single_position <= 1):
            raise ValueError(
                f"max_single_position 必须在 (0,1]，"
                f"实际 {self.max_single_position}")
        if not (0 < self.max_turnover_per_rebalance <= 1):
            raise ValueError(
                f"max_turnover_per_rebalance 必须在 (0,1]，"
                f"实际 {self.max_turnover_per_rebalance}")

    def to_dict(self) -> Dict:
        return asdict(self)
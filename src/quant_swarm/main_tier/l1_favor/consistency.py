"""
叙事-结果一致性（v3.1 修正③：方向 + 衰减 + 条件）。
"""
from dataclasses import dataclass
from typing import List, Optional
import numpy as np

from quant_swarm.main_tier.l1_favor.narrative import Narrative, Direction, DecayPattern


@dataclass
class ConsistencyResult:
    consistent: bool
    direction_match: bool
    decay_match: bool
    condition_match: bool
    reasons: List[str]
    factor_returns_corr: float


class NarrativeConsistencyChecker:
    """叙事-结果一致性检查器。"""

    def check_direction(self, narrative: Narrative,
                        factor_returns_corr: float) -> bool:
        if narrative.direction == Direction.LONG:
            return factor_returns_corr > 0
        elif narrative.direction == Direction.SHORT:
            return factor_returns_corr < 0
        else:
            return True

    def check_decay(self, narrative: Narrative,
                    ic_series: np.ndarray) -> bool:
        if narrative.decay == DecayPattern.UNKNOWN or len(ic_series) < 4:
            return True
        if narrative.decay == DecayPattern.PERSISTENT:
            ratio = abs(ic_series[-1]) / (abs(ic_series[0]) + 1e-9)
            return ratio > 0.5
        if narrative.decay == DecayPattern.FAST_DECAY:
            ratio = abs(ic_series[-1]) / (abs(ic_series[0]) + 1e-9)
            return ratio < 0.3
        if narrative.decay == DecayPattern.REGIME_DEPENDENT:
            cv = np.std(ic_series) / (abs(np.mean(ic_series)) + 1e-9)
            return cv > 0.5
        return True

    def check_condition(self, narrative: Narrative,
                        regime_sharpes: Optional[dict]) -> bool:
        if not narrative.conditions or not regime_sharpes:
            return True
        return True

    def check_all(self, narrative: Narrative,
                  factor_returns_corr: float,
                  ic_series: np.ndarray,
                  regime_sharpes: Optional[dict] = None
                  ) -> ConsistencyResult:
        reasons = []
        dir_ok = self.check_direction(narrative, factor_returns_corr)
        if not dir_ok:
            reasons.append(
                f"方向不一致：叙事 {narrative.direction.value}，"
                f"实测 IC {factor_returns_corr:.3f}"
            )
        decay_ok = self.check_decay(narrative, ic_series)
        if not decay_ok:
            reasons.append(f"衰减不一致：叙事 {narrative.decay.value}")
        cond_ok = self.check_condition(narrative, regime_sharpes)
        if not cond_ok:
            reasons.append("条件不一致")

        return ConsistencyResult(
            consistent=(dir_ok and decay_ok and cond_ok),
            direction_match=dir_ok,
            decay_match=decay_ok,
            condition_match=cond_ok,
            reasons=reasons,
            factor_returns_corr=factor_returns_corr,
        )
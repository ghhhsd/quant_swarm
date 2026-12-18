"""
叙事-结果一致性（方向 + 衰减 + 条件）。
"""
from dataclasses import dataclass
from typing import List, Optional
import numpy as np

from qagents.l1_favor import Narrative, Direction, DecayPattern
from qagents.l5_vag.result import ConsistencyResult


class NarrativeConsistencyChecker:
    """叙事-结果一致性检查器。"""

    def check_direction(self, narrative: Narrative,
                        factor_returns_corr: float) -> bool:
        if narrative.direction == Direction.LONG:
            return bool(factor_returns_corr > 0)
        elif narrative.direction == Direction.SHORT:
            return bool(factor_returns_corr < 0)
        else:
            return True

    def check_decay(self, narrative: Narrative,
                    ic_series: np.ndarray) -> bool:
        # Q127：结果必须是 Python bool。numpy 2.x 下 np.bool_ 不可 JSON 序列化，
        # 放行路径写 GATE_DECISION 事件时 content_hash json.dumps 直接 TypeError
        # （真机候选通过全部前置门后首次暴露）。
        if narrative.decay == DecayPattern.UNKNOWN or len(ic_series) < 4:
            return True
        if narrative.decay == DecayPattern.PERSISTENT:
            ratio = abs(ic_series[-1]) / (abs(ic_series[0]) + 1e-9)
            return bool(ratio > 0.5)
        if narrative.decay == DecayPattern.FAST_DECAY:
            ratio = abs(ic_series[-1]) / (abs(ic_series[0]) + 1e-9)
            return bool(ratio < 0.3)
        if narrative.decay == DecayPattern.REGIME_DEPENDENT:
            cv = np.std(ic_series) / (abs(np.mean(ic_series)) + 1e-9)
            return bool(cv > 0.5)
        return True

    def check_condition(self, narrative: Narrative,
                        regime_sharpes: Optional[dict]) -> bool:
        # v5.x：实现 regime 条件匹配（此前为恒 True 空桩）。
        # 叙事声明的 conditions 是 regime 标签（如 "bull"/"bear"/"sideways"）；
        # 声明了某个 regime 条件，则该 regime 的分段 Sharpe 必须 > 0，
        # 否则视为"条件不成立"（因子在声称有效的市况下实际失效）。
        if not narrative.conditions or not regime_sharpes:
            return True
        for cond in narrative.conditions:
            key = str(cond).lower()
            value = regime_sharpes.get(key)
            if value is None:
                continue
            # 兼容数值与带 sharpe 字段的对象
            if isinstance(value, (int, float)):
                if float(value) <= 0:
                    return False
            elif isinstance(value, dict):
                if float(value.get("sharpe", value.get("net_sharpe", 0.0))) <= 0:
                    return False
            elif hasattr(value, "net_sharpe"):
                if float(value.net_sharpe) <= 0:
                    return False
            elif hasattr(value, "sharpe"):
                if float(value.sharpe) <= 0:
                    return False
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
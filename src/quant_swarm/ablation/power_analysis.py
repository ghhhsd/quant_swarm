"""
实际功效计算。
"""
from dataclasses import dataclass
from typing import List
import numpy as np
from scipy import stats as scipy_stats

from ablation.efficacy_budget import EfficacyBudget


@dataclass
class PowerResult:
    """实际功效计算结果。"""
    layer: str
    observed_effect: float
    observed_power: float
    target_power: float
    n_obs_used: int
    available_batches: int
    required_batches: int
    evidence_strength: str
    note: str

    def to_dict(self):
        return {
            "layer": self.layer,
            "observed_effect": self.observed_effect,
            "observed_power": self.observed_power,
            "target_power": self.target_power,
            "n_obs_used": self.n_obs_used,
            "available_batches": self.available_batches,
            "required_batches": self.required_batches,
            "evidence_strength": self.evidence_strength,
            "note": self.note,
        }


class PowerAnalyzer:
    """实际功效分析器。"""

    def analyze(self, budget: EfficacyBudget,
                on_sharpes: List[float],
                off_sharpes: List[float]) -> PowerResult:
        n_on = len(on_sharpes)
        n_off = len(off_sharpes)
        n_total = n_on + n_off
        available_batches = min(n_on, n_off)
        required_batches = budget.required_batches()

        if n_on == 0 or n_off == 0:
            return PowerResult(
                layer=budget.layer, observed_effect=0.0,
                observed_power=0.0, target_power=budget.power,
                n_obs_used=n_total,
                available_batches=available_batches,
                required_batches=required_batches,
                evidence_strength="weak",
                note="样本不足（on 或 off 为空）",
            )

        mean_on = float(np.mean(on_sharpes))
        mean_off = float(np.mean(off_sharpes))
        observed_effect = mean_on - mean_off

        pooled_sd = float(np.sqrt(
            (np.var(on_sharpes, ddof=1) + np.var(off_sharpes, ddof=1)) / 2
        ))
        if not np.isfinite(pooled_sd) or pooled_sd < 1e-9:
            pooled_sd = 1.0
        observed_power = self._compute_power(
            effect=abs(observed_effect),
            n_per_group=min(n_on, n_off),
            alpha=budget.alpha,
            sd=pooled_sd,
        )

        if (observed_power >= budget.power
                and abs(observed_effect) >= budget.mde
                and available_batches >= required_batches):
            strength = "strong"
            note = (f"观测效应 {observed_effect:.3f} >= mde {budget.mde}, "
                    f"实际功效 {observed_power:.2f} >= 目标 {budget.power}")
        else:
            strength = "weak"
            reasons = []
            if observed_power < budget.power:
                reasons.append(
                    f"实际功效 {observed_power:.2f} < 目标 {budget.power}")
            if abs(observed_effect) < budget.mde:
                reasons.append(
                    f"观测效应 {observed_effect:.3f} < mde {budget.mde}")
            if available_batches < required_batches:
                reasons.append(
                    f"可用批次 {available_batches} < 所需 {required_batches}")
            note = "; ".join(reasons)

        return PowerResult(
            layer=budget.layer,
            observed_effect=observed_effect,
            observed_power=observed_power,
            target_power=budget.power,
            n_obs_used=n_total,
            available_batches=available_batches,
            required_batches=required_batches,
            evidence_strength=strength,
            note=note,
        )

    @staticmethod
    def _compute_power(effect: float, n_per_group: float,
                       alpha: float = 0.05, sd: float = 1.0) -> float:
        if n_per_group < 2:
            return 0.0
        z_alpha = scipy_stats.norm.ppf(1 - alpha / 2)
        # effect 是原始 Sharpe 差；先按样本内波动标准化为 Cohen's d，
        # 否则高信噪比样本会被错误判成功效不足。
        ncp = (effect / max(float(sd), 1e-9)) * np.sqrt(n_per_group / 2)
        power = (1 - scipy_stats.norm.cdf(z_alpha - ncp)
                 + scipy_stats.norm.cdf(-z_alpha - ncp))
        return float(power)
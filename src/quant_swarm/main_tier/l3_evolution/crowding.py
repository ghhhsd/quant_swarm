"""
持仓拥挤度（分层：内部重叠 + 外部代理）。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
import numpy as np
import polars as pl

from quant_swarm.main_tier.l3_evolution.factor import Factor
from quant_swarm.core.backtest import FactorEvaluator, PanelData


@dataclass
class CrowdingReport:
    internal_overlap: float
    external_proxy: Dict[str, float]
    flagged: bool
    reason: str
    sample_days: int


class CrowdingChecker:
    """持仓拥挤度检查（分层）。"""

    def __init__(self, max_internal_overlap: float = 0.70,
                 sample_days: int = 63):
        self.max_internal_overlap = max_internal_overlap
        self.sample_days = sample_days
        self._evaluator_cache: Dict[int, FactorEvaluator] = {}

    def _get_evaluator(self, panel: PanelData) -> FactorEvaluator:
        key = id(panel)
        if key not in self._evaluator_cache:
            self._evaluator_cache[key] = FactorEvaluator(panel)
        return self._evaluator_cache[key]

    def _get_positions(self, panel: PanelData, code: str) -> np.ndarray:
        evaluator = self._get_evaluator(panel)
        fv = np.nan_to_num(evaluator.evaluate(code), nan=0.0)
        z = _cross_zscore(fv)
        positions = np.where(z > 1.0, 1.0, np.where(z < -1.0, -1.0, 0.0))
        return positions[-self.sample_days:]

    def evaluate(self, panel: PanelData,
                 factors: List[Factor]) -> CrowdingReport:
        if len(factors) < 2:
            return CrowdingReport(
                0.0, self._external_proxy(panel), False,
                "候选不足 2 个，无法计算内部重叠", self.sample_days,
            )

        positions = [self._get_positions(panel, f.code) for f in factors]
        sims = []
        for i in range(len(positions)):
            for j in range(i + 1, len(positions)):
                a = positions[i].flatten()
                b = positions[j].flatten()
                norm = np.linalg.norm(a) * np.linalg.norm(b)
                if norm < 1e-9:
                    continue
                sims.append(abs(float(np.dot(a, b) / norm)))
        overlap = float(np.mean(sims)) if sims else 0.0

        external = self._external_proxy(panel)
        flagged = overlap > self.max_internal_overlap
        reason = (f"内部持仓重叠 {overlap:.2f} > {self.max_internal_overlap}"
                  if flagged else "ok")
        return CrowdingReport(overlap, external, flagged, reason,
                              self.sample_days)

    @staticmethod
    def _external_proxy(panel: PanelData) -> Dict[str, float]:
        proxies = {}
        try:
            turn_arr = panel.get("turnover")
            proxies["turnover_q90"] = float(np.nanpercentile(turn_arr, 90))

            ret_arr = panel.get("returns")
            cross_dispersion = np.nanstd(ret_arr, axis=1)
            proxies["return_dispersion"] = float(np.nanmean(cross_dispersion))

            vol_arr = panel.get("volume")
            concentration = []
            for row in vol_arr:
                total = np.nansum(row)
                if total > 0:
                    top_n = max(1, int(len(row) * 0.2))
                    top_sum = np.nansum(np.sort(row)[-top_n:])
                    concentration.append(top_sum / total)
            proxies["volume_concentration"] = float(np.nanmean(concentration))
        except Exception:
            pass
        return proxies


def _cross_zscore(x: np.ndarray) -> np.ndarray:
    m = np.nanmean(x, axis=1, keepdims=True)
    s = np.nanstd(x, axis=1, keepdims=True)
    return (x - m) / (s + 1e-9)
"""
外部拥挤代理（单独列，不约束）。
"""
from dataclasses import dataclass
from typing import Dict
import numpy as np

from core.backtest import PanelData


@dataclass
class ExternalProxyReport:
    """外部拥挤代理报告。"""
    metrics: Dict[str, float]
    n_metrics: int
    note: str = "外部拥挤代理仅用于观测，不参与约束判定"

    def to_dict(self):
        return {
            "metrics": dict(self.metrics),
            "n_metrics": self.n_metrics,
            "note": self.note,
        }


class ExternalProxyExtractor:
    """外部拥挤代理提取器。"""

    def extract(self, panel: PanelData) -> ExternalProxyReport:
        metrics = {}
        try:
            turn_arr = panel.get("turnover")
            metrics["turnover_q90"] = float(np.nanpercentile(turn_arr, 90))
            metrics["turnover_q50"] = float(np.nanpercentile(turn_arr, 50))

            ret_arr = panel.get("returns")
            cross_dispersion = np.nanstd(ret_arr, axis=1)
            metrics["return_dispersion"] = float(np.nanmean(cross_dispersion))
            metrics["return_dispersion_q90"] = float(np.nanpercentile(
                cross_dispersion, 90))

            vol_arr = panel.get("volume")
            concentration = []
            for row in vol_arr:
                total = np.nansum(row)
                if total > 0:
                    top_n = max(1, int(len(row) * 0.2))
                    top_sum = np.nansum(np.sort(row)[-top_n:])
                    concentration.append(top_sum / total)
            metrics["volume_concentration"] = float(np.nanmean(concentration))

            market_vol = np.nanstd(ret_arr, axis=1)
            metrics["market_vol_q90"] = float(np.nanpercentile(market_vol, 90))

        except Exception:
            pass

        return ExternalProxyReport(metrics=metrics, n_metrics=len(metrics))
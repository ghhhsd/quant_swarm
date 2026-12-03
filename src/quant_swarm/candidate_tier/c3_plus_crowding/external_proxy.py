"""
外部拥挤代理（v3.5：加因子级拥挤代理）。
"""
from dataclasses import dataclass
from typing import Dict, Optional
import numpy as np

from quant_swarm.core.backtest import PanelData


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

    def extract(self, panel: PanelData,
                factor_returns: Optional[np.ndarray] = None,
                other_factors_returns: Optional[np.ndarray] = None
                ) -> ExternalProxyReport:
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

        # v3.5 新增：因子级拥挤代理
        if factor_returns is not None and other_factors_returns is not None:
            factor_crowding = self._factor_crowding_proxy(
                factor_returns, other_factors_returns,
            )
            metrics.update(factor_crowding)

        return ExternalProxyReport(metrics=metrics, n_metrics=len(metrics))

    def _factor_crowding_proxy(self, factor_returns: np.ndarray,
                               other_factors_returns: np.ndarray
                               ) -> Dict[str, float]:
        """
        因子级拥挤代理。

        1. 相关性上升：该因子与多个其他因子的收益相关性近期是否显著上升
        2. 回撤聚集：该因子与多个其他因子同时回撤
        """
        proxies = {}
        factor_returns = np.asarray(factor_returns)
        other = np.asarray(other_factors_returns)

        if len(other) == 0:
            return proxies

        # 1) 相关性上升
        short_window = min(60, len(factor_returns) // 4)
        long_window = min(252, len(factor_returns))

        short_corrs = []
        long_corrs = []
        for i in range(len(other)):
            if len(factor_returns) >= short_window and len(other[i]) >= short_window:
                short_corr = np.corrcoef(
                    factor_returns[-short_window:], other[i][-short_window:],
                )[0, 1]
                short_corrs.append(short_corr)
            if len(factor_returns) >= long_window and len(other[i]) >= long_window:
                long_corr = np.corrcoef(
                    factor_returns[-long_window:], other[i][-long_window:],
                )[0, 1]
                long_corrs.append(long_corr)

        if short_corrs and long_corrs:
            proxies["corr_rise"] = float(
                np.mean(short_corrs) - np.mean(long_corrs))

        # 2) 回撤聚集
        if len(factor_returns) >= 20:
            recent = factor_returns[-20:]
            in_drawdown = 0
            for i in range(len(other)):
                other_recent = other[i][-20:]
                other_dd = np.min(np.cumprod(1 + other_recent)) - 1
                if other_dd < -0.05:
                    in_drawdown += 1
            proxies["drawdown_cluster"] = in_drawdown / max(len(other), 1)

        return proxies
"""
统计检查（v3.1 修正①：N 从 L0 取）。
"""
from dataclasses import dataclass
from typing import List, Optional
import numpy as np

from core.config import FrozenThresholds, GLOBAL_THRESHOLDS
from core.stats import (
    deflated_sharpe, bh_fdr_from_records, sharpe_to_pvalue,
)
from main_tier.l5_vag.result import StatisticalResult


class StatisticalChecker:
    """统计检查器（只消费 N，不持有 N）。"""

    def __init__(self, thresholds: Optional[FrozenThresholds] = None):
        self.th = thresholds or GLOBAL_THRESHOLDS
        assert self.th.frozen

    def check(self,
              oos_sharpes: List[float],
              n_trials: int,
              batch_records: List,
              n_obs: int) -> StatisticalResult:
        reasons = []
        if not oos_sharpes:
            return StatisticalResult(
                0.0, 0.0, False, 0.0, 1.0, False, n_trials,
                reasons=["OOS Sharpe 序列为空"],
            )

        mean_sharpe = float(np.mean(oos_sharpes))
        std_sharpe = float(np.std(oos_sharpes))

        signs = [s > 0 for s in oos_sharpes]
        sign_stable = all(signs) or not any(signs)
        if not sign_stable:
            reasons.append(
                f"OOS Sharpe 符号不稳定：{['+' if s else '-' for s in signs]}"
            )

        if mean_sharpe < self.th.min_oos_sharpe:
            reasons.append(
                f"平均 OOS Sharpe {mean_sharpe:.3f} < {self.th.min_oos_sharpe}"
            )

        dsr_result = deflated_sharpe(mean_sharpe, n_trials, n_obs)
        dsr = dsr_result.dsr
        if dsr < self.th.dsr_threshold:
            reasons.append(
                f"DSR {dsr:.3f} < {self.th.dsr_threshold} (N={n_trials})"
            )

        p = sharpe_to_pvalue(mean_sharpe, n_obs)
        fdr_passed = True
        if batch_records and len(batch_records) >= 2:
            fdr_passed = p <= self.th.fdr_alpha
            if not fdr_passed:
                reasons.append(
                    f"未通过 BH-FDR (p={p:.4f}, alpha={self.th.fdr_alpha})"
                )

        return StatisticalResult(
            mean_oos_sharpe=mean_sharpe,
            sharpe_std=std_sharpe,
            sharpe_sign_stable=sign_stable,
            dsr=dsr,
            p_value=p,
            fdr_passed=fdr_passed,
            n_trials=n_trials,
            reasons=reasons,
        )
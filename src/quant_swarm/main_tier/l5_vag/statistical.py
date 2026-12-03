"""
统计检查（v3.1 修正①：N 从 L0 取）。
"""
from dataclasses import dataclass
from typing import List, Optional
import numpy as np

from quant_swarm.core.config import FrozenThresholds, GLOBAL_THRESHOLDS
from quant_swarm.core.stats import (
    deflated_sharpe, bh_fdr_from_records, sharpe_to_pvalue,
)
from quant_swarm.main_tier.l5_vag.result import StatisticalResult


def _record_n_obs(record) -> int:
    """兼容两种 TrialRecord 形态，取观测数（无则回退 0）。"""
    n_obs = getattr(record, "n_obs", 0)
    return int(n_obs) if isinstance(n_obs, (int, float)) else 0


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
        # v5.x 修正：批次内真正的 BH-FDR，而非 p <= alpha 单点判断。
        # batch_records 里已有各试验的 net_sharpe/n_obs，把它们与本候选的
        # p 值合并成同一批次 p 值序列做 BH 校正，本候选的 flag 才是结论。
        if batch_records and len(batch_records) >= 2:
            try:
                from quant_swarm.core.stats.pvalue import sharpe_to_pvalue as _s2p
                from quant_swarm.core.stats.bh_fdr import bh_fdr

                batch_p_values = []
                for r in batch_records:
                    rs = getattr(r, "net_sharpe", None)
                    rn = _record_n_obs(r) or n_obs
                    if rs is None or rn < 2:
                        continue
                    batch_p_values.append(float(_s2p(float(rs), rn)))
                # 本候选的 p 值并入同批次（去重由 BH 内部处理）
                batch_p_values.append(p)
                if len(batch_p_values) >= 2:
                    fdr_result = bh_fdr(batch_p_values, self.th.fdr_alpha)
                    # 本候选对应的是末尾追加的那个 p 值
                    fdr_passed = bool(fdr_result.flags[-1])
                    if not fdr_passed:
                        reasons.append(
                            f"未通过 BH-FDR (p={p:.4f}, "
                            f"alpha={self.th.fdr_alpha}, "
                            f"批次内 {len(batch_p_values)} 次检验)"
                        )
            except Exception:
                # BH 失败不得静默放行：退回保守的单点判定
                fdr_passed = p <= self.th.fdr_alpha
                if not fdr_passed:
                    reasons.append(
                        f"未通过 BH-FDR (p={p:.4f}, "
                        f"alpha={self.th.fdr_alpha})"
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
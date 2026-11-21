"""
组合边际增益。
"""
from typing import List, Callable, Optional
from main_tier.l5_vag.result import MarginalResult
from core.event_log import EventLog, GLOBAL_EVENT_LOG


class MarginalGainChecker:
    """组合边际增益检查器。

    v5.6：补齐 VaGGate 构造时已经传入但本类未声明的四个参数
    （weighting / fdr_alpha / use_fdr / event_log）。此前会直接 TypeError，
    导致整个 VaGGate 无法构造。参数保留供后续 BH-FDR 边际校正使用；
    当前 check() 维持单点判定，不改变既有通过条件。
    """

    def __init__(self, threshold: float = 0.02,
                 weighting: str = "equal",
                 fdr_alpha: float = 0.05,
                 use_fdr: bool = False,
                 event_log: Optional[EventLog] = None):
        self.threshold = threshold
        self.weighting = weighting
        self.fdr_alpha = fdr_alpha
        self.use_fdr = use_fdr
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def check(self, existing_codes: List[str],
              new_code: str,
              portfolio_sharpe_fn: Callable[[List[str]], float],
              batch_marginal_gains: Optional[List[float]] = None
              ) -> MarginalResult:
        base = portfolio_sharpe_fn(existing_codes) if existing_codes else 0.0
        new = portfolio_sharpe_fn(existing_codes + [new_code])
        gain = new - base
        passed = gain >= self.threshold

        reasons = []
        if not passed:
            reasons.append(f"边际增益 {gain:.4f} < {self.threshold:.4f}")

        # 可选：同批次边际增益的 BH-FDR 校正（N 口径来自 L0）。
        # 只在提供了批次 p 值且显式开启时生效，避免改变既有单因子判定。
        if self.use_fdr and batch_marginal_gains:
            from core.stats import bh_fdr
            _, rejected = bh_fdr(batch_marginal_gains, self.fdr_alpha)
            if rejected and not rejected[-1]:
                passed = False
                reasons.append(
                    f"未通过边际增益 BH-FDR (alpha={self.fdr_alpha})")

        return MarginalResult(
            base_sharpe=float(base),
            new_sharpe=float(new),
            marginal_gain=float(gain),
            threshold=self.threshold,
            passed=passed,
            reason=("ok" if not reasons else "; ".join(reasons)),
        )
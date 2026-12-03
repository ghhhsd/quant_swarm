"""
组合边际增益。
"""
from typing import List, Callable, Optional
from quant_swarm.main_tier.l5_vag.result import MarginalResult
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core.stats.newey_west import newey_west_t_test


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

    def marginal_gain_pvalue(self,
                             portfolio_returns_fn: Callable[[List[str]], object],
                             existing_codes: List[str],
                             new_code: str) -> Optional[float]:
        """边际增益的 Newey-West p 值（用于批次内 BH-FDR 校正）。

        portfolio_returns_fn 返回 ndarray 或带 net_returns 属性的对象。
        组合收益序列用 NW 检验，p 值作为该候选"边际增益是否显著"的证伪强度。
        """
        import numpy as np

        def _extract(codes):
            r = portfolio_returns_fn(codes)
            if isinstance(r, np.ndarray):
                return np.asarray(r, dtype=float)
            for attr in ("net_returns", "returns", "values"):
                if hasattr(r, attr):
                    v = getattr(r, attr)
                    if isinstance(v, np.ndarray):
                        return np.asarray(v, dtype=float)
            return None

        base_ret = _extract(existing_codes) if existing_codes else None
        new_ret = _extract(existing_codes + [new_code])
        if new_ret is None or len(new_ret) < 10:
            return None
        if base_ret is not None:
            min_len = min(len(base_ret), len(new_ret))
            diff = new_ret[:min_len] - base_ret[:min_len]
        else:
            diff = new_ret
        if len(diff) < 10:
            return None
        nw = newey_west_t_test(diff, np.zeros_like(diff))
        return float(nw.p_value)

    def check(self, existing_codes: List[str],
              new_code: str,
              portfolio_sharpe_fn: Callable[[List[str]], float],
              batch_marginal_gains: Optional[List[float]] = None,
              current_index: Optional[int] = None
              ) -> MarginalResult:
        base = portfolio_sharpe_fn(existing_codes) if existing_codes else 0.0
        new = portfolio_sharpe_fn(existing_codes + [new_code])
        gain = new - base
        passed = gain >= self.threshold

        reasons = []
        if not passed:
            reasons.append(f"边际增益 {gain:.4f} < {self.threshold:.4f}")

        # 可选：同批次边际增益 p 值的 BH-FDR 校正（N 口径来自 L0）。
        # batch_marginal_gains 是"边际增益的 p 值"序列（由调用方用 NW 检验
        # 得到）；current_index 标明本候选在序列中的位置，据此取它的 flag。
        # 只在显式开启且提供 p 值时生效，避免改变既有单因子判定。
        if self.use_fdr and batch_marginal_gains:
            from quant_swarm.core.stats import bh_fdr
            fdr_result = bh_fdr(list(batch_marginal_gains), self.fdr_alpha)
            idx = current_index if current_index is not None else -1
            if 0 <= idx < len(fdr_result.flags):
                flag = bool(fdr_result.flags[idx])
            else:
                flag = bool(fdr_result.flags[-1]) if fdr_result.flags else True
            if not flag:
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
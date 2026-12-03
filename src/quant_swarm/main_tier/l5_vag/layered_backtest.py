"""
分层回测（v3.5 新增）。

关键设计：
1. 按因子值分 n_groups 组，检查：
   - 多空收益单调性（Spearman 秩相关）
   - top/bottom 组的 t 统计量
   - 因子衰减：IC 序列首尾比
2. 统计显著 ≠ 经济学有效。分层回测过滤"极端值驱动的伪因子"。
3. 失败归为 GATE_REJECTED，回灌负样本库（不是机制模板库）。
"""
from dataclasses import dataclass
from typing import List, Optional, Dict
import numpy as np
from scipy import stats as scipy_stats

from quant_swarm.core.stats.newey_west import newey_west_t_test


@dataclass
class LayeredBacktestResult:
    """分层回测结果。"""
    ok: bool
    monotonicity: float
    top_t_stat: float
    bottom_t_stat: float
    decay_ratio: float
    group_returns: List[float]
    reason: Optional[str] = None

    def to_dict(self):
        return {
            "ok": self.ok,
            "monotonicity": self.monotonicity,
            "top_t_stat": self.top_t_stat,
            "bottom_t_stat": self.bottom_t_stat,
            "decay_ratio": self.decay_ratio,
            "group_returns": self.group_returns,
            "reason": self.reason,
        }


class LayeredBacktestChecker:
    """分层回测检查器。"""

    def __init__(self,
                 n_groups: int = 5,
                 min_monotonicity: float = 0.6,
                 min_t_stat: float = 1.5,
                 min_decay_ratio: float = 0.4):
        self.n_groups = n_groups
        self.min_monotonicity = min_monotonicity
        self.min_t_stat = min_t_stat
        self.min_decay_ratio = min_decay_ratio

    def check(self, factor_values: np.ndarray,
              forward_returns: np.ndarray,
              oos_start: int = 0,
              oos_end: Optional[int] = None) -> LayeredBacktestResult:
        """
        分层回测。

        factor_values：(T, A) 因子值
        forward_returns：(T, A) 下期收益
        """
        if oos_end is None:
            oos_end = len(factor_values)

        fv = factor_values[oos_start:oos_end]
        fr = forward_returns[oos_start:oos_end]

        if len(fv) < self.n_groups * 2:
            return LayeredBacktestResult(
                ok=False, monotonicity=0.0, top_t_stat=0.0,
                bottom_t_stat=0.0, decay_ratio=0.0,
                group_returns=[], reason="样本不足",
            )

        # 每期按因子值分 n_groups 组，计算各组平均下期收益
        group_returns_per_period = []
        for t in range(len(fv) - 1):
            row = fv[t]
            ret_row = fr[t + 1]
            valid = ~np.isnan(row) & ~np.isnan(ret_row)
            if valid.sum() < self.n_groups * 2:
                continue
            row_v = row[valid]
            ret_v = ret_row[valid]
            order = np.argsort(row_v)
            groups = np.array_split(order, self.n_groups)
            period_returns = [ret_v[g].mean() for g in groups]
            group_returns_per_period.append(period_returns)

        if not group_returns_per_period:
            return LayeredBacktestResult(
                ok=False, monotonicity=0.0, top_t_stat=0.0,
                bottom_t_stat=0.0, decay_ratio=0.0,
                group_returns=[], reason="无有效分组",
            )

        group_returns_arr = np.array(group_returns_per_period)
        mean_group_returns = group_returns_arr.mean(axis=0).tolist()

        # 单调性
        if self.n_groups >= 2:
            spearman, _ = scipy_stats.spearmanr(
                range(self.n_groups), mean_group_returns,
            )
            monotonicity = float(spearman) if not np.isnan(spearman) else 0.0
        else:
            monotonicity = 0.0

        # top / bottom 组的 t 统计量
        top_returns = group_returns_arr[:, -1]
        bottom_returns = group_returns_arr[:, 0]

        nw_top = newey_west_t_test(top_returns, np.zeros_like(top_returns))
        nw_bottom = newey_west_t_test(bottom_returns,
                                      np.zeros_like(bottom_returns))

        top_t = abs(nw_top.t_stat)
        bottom_t = abs(nw_bottom.t_stat)

        # 因子衰减
        ic_series = self._compute_rolling_ic(fv, fr, window=20)
        if len(ic_series) >= 2:
            decay_ratio = abs(ic_series[-1]) / (abs(ic_series[0]) + 1e-9)
        else:
            decay_ratio = 0.0

        reasons = []
        if abs(monotonicity) < self.min_monotonicity:
            reasons.append(
                f"单调性 {monotonicity:.2f} < {self.min_monotonicity}")
        if max(top_t, bottom_t) < self.min_t_stat:
            reasons.append(
                f"top/bottom t 统计量 max({top_t:.2f}, {bottom_t:.2f}) "
                f"< {self.min_t_stat}")
        if decay_ratio < self.min_decay_ratio:
            reasons.append(
                f"衰减比 {decay_ratio:.2f} < {self.min_decay_ratio}")

        return LayeredBacktestResult(
            ok=len(reasons) == 0,
            monotonicity=monotonicity,
            top_t_stat=top_t,
            bottom_t_stat=bottom_t,
            decay_ratio=decay_ratio,
            group_returns=mean_group_returns,
            reason="; ".join(reasons) if reasons else None,
        )

    def _compute_rolling_ic(self, fv: np.ndarray, fr: np.ndarray,
                            window: int = 20) -> np.ndarray:
        """计算滚动 IC 序列。"""
        ics = []
        for t in range(window, len(fv)):
            fv_window = fv[t - window:t]
            fr_window = fr[t - window:t]
            period_ics = []
            for i in range(len(fv_window)):
                fv_row = fv_window[i]
                fr_row = fr_window[i]
                valid = ~np.isnan(fv_row) & ~np.isnan(fr_row)
                if valid.sum() < 10:
                    continue
                if np.std(fv_row[valid]) < 1e-9:
                    continue
                ic = np.corrcoef(fv_row[valid], fr_row[valid])[0, 1]
                if not np.isnan(ic):
                    period_ics.append(ic)
            if period_ics:
                ics.append(np.mean(period_ics))
        return np.array(ics)
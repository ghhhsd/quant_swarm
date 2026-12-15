"""
Newey-West 调整的 t 检验（层增益用）。

为什么不用 DSR：
- DSR 校正的是"因子 Sharpe 的多重检验"，不是"层增益"。
- 层增益是时间序列上的成本后差值，有自相关，普通 t 检验会高估显著性。
- Newey-West 用 HAC 标准误处理自相关。

为什么不用普通 t 检验：
- 日频收益不是独立同分布，残差有自相关。
- 普通 t 检验的标准误被低估，t 统计量被高估。
"""
from dataclasses import dataclass
from typing import List, Optional
import numpy as np
from scipy import stats as scipy_stats


@dataclass
class NeweyWestResult:
    """Newey-West 检验结果。"""
    mean_diff: float
    t_stat: float
    p_value: float
    n_obs: int
    lag: int
    standard_error: float

    def to_dict(self):
        return {
            "mean_diff": self.mean_diff,
            "t_stat": self.t_stat,
            "p_value": self.p_value,
            "n_obs": self.n_obs,
            "lag": self.lag,
            "standard_error": self.standard_error,
        }


def newey_west_t_test(on_returns: np.ndarray,
                      off_returns: np.ndarray,
                      lag: Optional[int] = None) -> NeweyWestResult:
    """
    Newey-West 调整的 t 检验。

    on_returns：开启该层时的组合收益序列
    off_returns：关闭该层时的组合收益序列
    lag：HAC 滞后阶数（默认 Newey-West 经验公式：floor(4*(T/100)^(2/9))）
    """
    diff = np.asarray(on_returns) - np.asarray(off_returns)
    n = len(diff)
    if n < 10:
        return NeweyWestResult(
            mean_diff=float(np.mean(diff)) if n > 0 else 0.0,
            t_stat=0.0, p_value=1.0, n_obs=n, lag=0,
            standard_error=0.0,
        )

    mean_diff = float(np.mean(diff))
    if lag is None:
        lag = int(np.floor(4 * (n / 100) ** (2 / 9)))

    # Newey-West HAC 标准误
    demeaned = diff - mean_diff
    gamma_0 = float(np.mean(demeaned ** 2))
    var = gamma_0
    for j in range(1, lag + 1):
        weight = 1 - j / (lag + 1)  # Bartlett 核
        gamma_j = float(np.mean(demeaned[j:] * demeaned[:-j]))
        var += 2 * weight * gamma_j
    se = np.sqrt(max(var, 1e-12) / n)

    t_stat = mean_diff / se if se > 0 else 0.0
    p_value = float(2 * (1 - scipy_stats.norm.cdf(abs(t_stat))))

    return NeweyWestResult(
        mean_diff=mean_diff,
        t_stat=float(t_stat),
        p_value=p_value,
        n_obs=n,
        lag=lag,
        standard_error=float(se),
    )
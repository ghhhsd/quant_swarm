"""
因子值计算（向量化）。

关键设计：
1. 在面板上求值表达式，返回 (T, A) 因子值矩阵。
2. 函数实现与 DSL 签名一致。
3. 时间序列函数用 sliding_window_view 向量化。
"""
from typing import Dict, Any
import numpy as np

from core.backtest.panel import PanelData


class FactorEvaluator:
    """因子值计算器。"""

    def __init__(self, panel: PanelData):
        self.panel = panel
        self._funcs = self._build_funcs()

    def _build_funcs(self) -> Dict[str, Any]:
        return {
            "ts_mean": lambda x, w: _ts_rolling(x, int(w), np.mean),
            "ts_std": lambda x, w: _ts_rolling(x, int(w), np.std),
            "ts_sum": lambda x, w: _ts_rolling(x, int(w), np.sum),
            "ts_max": lambda x, w: _ts_rolling(x, int(w), np.max),
            "ts_min": lambda x, w: _ts_rolling(x, int(w), np.min),
            "ts_rank": lambda x, w: _ts_rolling(x, int(w), _rank_last),
            "abs": np.abs,
            "log": lambda x: np.log(np.abs(x) + 1e-9),
            "sqrt": lambda x: np.sqrt(np.abs(x)),
            "sign": np.sign,
            "clip": lambda x, lo, hi: np.clip(x, lo, hi),
            "rank": _cross_rank,
            "zscore": _cross_zscore,
        }

    def evaluate(self, code: str) -> np.ndarray:
        """求值表达式，返回 (T, A) 因子值矩阵。"""
        env = {"__builtins__": {}}
        env.update(self._funcs)
        env.update(self.panel.fields)
        try:
            result = eval(code, env, {})
        except Exception as e:
            raise ValueError(f"表达式求值失败: {e}")
        return np.asarray(result, dtype=float)

    def evaluate_batch(self, codes: list) -> np.ndarray:
        """批量求值，返回 (N, T, A) 因子值张量。"""
        results = [self.evaluate(code) for code in codes]
        return np.stack(results, axis=0)


# =============================================================================
# 辅助函数（向量化实现）
# =============================================================================

def _ts_rolling(x: np.ndarray, w: int, fn) -> np.ndarray:
    """
    时间序列滚动窗口（向量化）。

    windows 形状为 (T-w+1, A, w)，归约必须沿窗口维 axis=2，
    输出 (T-w+1, A) 后从下标 w-1 写回，表示"截至当日"的窗口。
    """
    x = np.asarray(x, dtype=float)
    w = int(w)
    if w <= 0 or w > len(x):
        return np.full(x.shape, np.nan, dtype=float)
    windows = np.lib.stride_tricks.sliding_window_view(x, w, axis=0)
    out = np.full(x.shape, np.nan, dtype=float)
    if fn is _rank_last:
        out[w - 1:] = fn(windows)
    else:
        out[w - 1:] = fn(windows, axis=2)
    return out


def _rank_last(a: np.ndarray, axis=None) -> np.ndarray:
    """滚动窗口内最后一个元素的截面排名，(T-w+1, A, w) -> (T-w+1, A)。"""
    last = np.take(a, -1, axis=-1)
    return (a < last[..., None]).sum(axis=-1) / a.shape[-1]


def _cross_rank(x: np.ndarray) -> np.ndarray:
    """截面排名。"""
    return np.apply_along_axis(
        lambda row: (row.argsort().argsort() + 1) / len(row), 1, x
    )


def _cross_zscore(x: np.ndarray) -> np.ndarray:
    """截面 zscore。"""
    m = np.nanmean(x, axis=1, keepdims=True)
    s = np.nanstd(x, axis=1, keepdims=True)
    return (x - m) / (s + 1e-9)
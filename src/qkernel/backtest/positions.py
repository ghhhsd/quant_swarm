"""
持仓构造（截面 zscore → 多空）。

关键设计：
1. 因子值 → 截面 zscore → 多空持仓。
2. z > long_threshold → 多头；z < short_threshold → 空头。
3. 行归一化到权重和为 1。
4. v6.23 M1：可选传入可交易性掩码，屏蔽涨跌停/停牌/无数据日。
"""
from typing import Optional
import numpy as np

from qkernel.backtest.factor_eval import suppress_empty_slice_warnings


class PositionBuilder:
    """持仓构造器。"""

    def __init__(self,
                 long_threshold: float = 1.0,
                 short_threshold: float = -1.0):
        self.long_threshold = long_threshold
        self.short_threshold = short_threshold

    def build(self, factor_values: np.ndarray,
              mask: Optional[np.ndarray] = None) -> np.ndarray:
        """单因子：因子值 → 持仓。

        mask：可交易性掩码 (T, A)，True=可交易。None 表示全可交易。
        """
        z = _cross_zscore(factor_values)
        positions = np.where(
            z > self.long_threshold, 1.0,
            np.where(z < self.short_threshold, -1.0, 0.0),
        )
        if mask is not None:
            positions = positions * np.asarray(mask, dtype=float)
        row_sums = np.abs(positions).sum(axis=1, keepdims=True)
        row_sums = np.where(row_sums < 1e-9, 1.0, row_sums)
        return positions / row_sums

    def build_batch(self, factor_tensor: np.ndarray,
                    mask: Optional[np.ndarray] = None) -> np.ndarray:
        """批量：因子值张量 (N, T, A) → 持仓张量 (N, T, A)。"""
        z = _cross_zscore_batch(factor_tensor)
        positions = np.where(
            z > self.long_threshold, 1.0,
            np.where(z < self.short_threshold, -1.0, 0.0),
        )
        if mask is not None:
            positions = positions * np.asarray(mask, dtype=float)[None, :, :]
        row_sums = np.abs(positions).sum(axis=2, keepdims=True)
        row_sums = np.where(row_sums < 1e-9, 1.0, row_sums)
        return positions / row_sums


def _cross_zscore(x: np.ndarray) -> np.ndarray:
    with suppress_empty_slice_warnings():
        m = np.nanmean(x, axis=1, keepdims=True)
        s = np.nanstd(x, axis=1, keepdims=True)
        return (x - m) / (s + 1e-9)


def _cross_zscore_batch(x: np.ndarray) -> np.ndarray:
    with suppress_empty_slice_warnings():
        m = np.nanmean(x, axis=2, keepdims=True)
        s = np.nanstd(x, axis=2, keepdims=True)
        return (x - m) / (s + 1e-9)
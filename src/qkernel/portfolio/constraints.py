"""
组合约束优化（v3.5 新增）。

关键设计：
1. 用"裁剪+归一化"而非完整 QP 求解（避免引入 cvxpy）。
2. 单票上限：超过上限的权重被裁剪，剩余按比例重分配。
3. 换手上限：单次调仓换手超过上限时，按比例缩放到上限。
4. 迭代直到收敛或达到最大迭代次数。
"""
from dataclasses import dataclass
from typing import Optional
import numpy as np


@dataclass
class ConstraintResult:
    """约束优化结果。"""
    ok: bool
    positions: np.ndarray
    single_position_violations: int
    turnover_scaled: bool
    iterations: int
    reason: Optional[str] = None


class PortfolioConstrainer:
    """组合约束优化器。"""

    def __init__(self,
                 max_single_position: float = 0.05,
                 max_turnover: float = 0.30,
                 max_iterations: int = 10,
                 tolerance: float = 1e-6):
        self.max_single_position = max_single_position
        self.max_turnover = max_turnover
        self.max_iterations = max_iterations
        self.tolerance = tolerance

    def apply(self, positions: np.ndarray,
              prev_positions: Optional[np.ndarray] = None
              ) -> ConstraintResult:
        """应用约束。"""
        n_violations = 0
        turnover_scaled = False
        result = positions.copy()

        # 1) 单票上限
        for iteration in range(self.max_iterations):
            row_sums = np.abs(result).sum(axis=1, keepdims=True)
            row_sums = np.where(row_sums < 1e-9, 1.0, row_sums)
            result = result / row_sums

            over_mask = np.abs(result) > self.max_single_position
            if not over_mask.any():
                break

            n_violations += over_mask.sum()
            result = np.clip(
                result, -self.max_single_position, self.max_single_position,
            )

            row_sums = np.abs(result).sum(axis=1, keepdims=True)
            residual = 1.0 - row_sums
            free_mask = np.abs(result) < self.max_single_position - self.tolerance
            free_abs = np.abs(result) * free_mask
            free_sum = free_abs.sum(axis=1, keepdims=True)

            if np.all(free_sum < 1e-9):
                break

            scale = residual / (free_sum + 1e-9)
            result = result + np.sign(result) * free_abs * scale

            new_row_sums = np.abs(result).sum(axis=1, keepdims=True)
            if np.all(np.abs(new_row_sums - 1.0) < self.tolerance):
                break

        # 2) 换手上限
        if prev_positions is not None and len(result) > 0:
            min_len = min(len(result), len(prev_positions))
            result_slice = result[-min_len:]
            prev_slice = prev_positions[-min_len:]
            turnover = np.abs(result_slice - prev_slice).sum(axis=1)
            over_turnover = turnover > self.max_turnover
            if over_turnover.any():
                scale = np.where(
                    over_turnover,
                    self.max_turnover / (turnover + 1e-9),
                    1.0,
                    )
                result_slice = prev_slice + scale[:, None] * (result_slice - prev_slice)
                result[-min_len:] = result_slice
                turnover_scaled = True
                row_sums = np.abs(result).sum(axis=1, keepdims=True)
                row_sums = np.where(row_sums < 1e-9, 1.0, row_sums)
                result = result / row_sums

        return ConstraintResult(
            ok=True,
            positions=result,
            single_position_violations=int(n_violations),
            turnover_scaled=turnover_scaled,
            iterations=self.max_iterations,
        )
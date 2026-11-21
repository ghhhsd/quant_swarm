"""within-skill 时序断点检验（intercept shift）。

出处：Chow test（Chow, 1960, Econometrica）的截距移动简化版；
      不引入 statsmodels 全量 Chow test，只做"前后两段均值差 + Welch t 检验"，
      这是 intercept shift 的最小可证伪形式。

为什么不用 ablation/efficacy_budget.py：
  - efficacy_budget.py 只提供 mde 声明与功效预算，不含断点检验函数（已核验）。
  - 若 v5.1 的 ablation/ 下另有断点检验工具，应改为复用本模块，而非重复实现。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Dict, Any

try:
    from scipy import stats as scipy_stats
    _HAS_SCIPY = True
except ImportError:  # pragma: no cover
    _HAS_SCIPY = False

# TODO(v5.4): 若 v5.1 的 ablation/ 下已有断点检验（如 chow_test / intercept_shift），
#   应改为复用，而非本层重复实现。
#   为什么：避免两套断点检验逻辑漂移。
#   预期阶段：v5.4
#   关联组件：ablation/（需盘点）


@dataclass(frozen=True)
class InterceptShiftResult:
    """断点检验结果。"""
    shift: float            # 后段均值 - 前段均值
    p_value: float          # Welch t 检验 p 值
    effect_size: float      # Cohen's d（近似）
    significant: bool       # p < alpha 且 |shift| >= mde
    n_before: int
    n_after: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "shift": self.shift,
            "p_value": self.p_value,
            "effect_size": self.effect_size,
            "significant": self.significant,
            "n_before": self.n_before,
            "n_after": self.n_after,
        }


def within_skill_intercept_shift(
        before_scores: List[float],
        after_scores: List[float],
        mde: float,
        alpha: float = 0.05,
) -> InterceptShiftResult:
    """within-skill 截距移动检验（Welch t 检验 + mde 门限）。

    判定 significant 的条件（两者同时满足）：
      1) Welch t 检验 p < alpha
      2) |shift| >= mde（经济先验反推的最小可检测效应）

    为什么用 mde 做第二道门：
      统计显著不等于经济显著；mde 由 EfficacyBudget 事前声明，
      避免"大样本下微小差异也显著"的假阳性。
    """
    n_b = len(before_scores)
    n_a = len(after_scores)
    if n_b == 0 or n_a == 0:
        return InterceptShiftResult(
            shift=0.0, p_value=1.0, effect_size=0.0,
            significant=False, n_before=n_b, n_after=n_a,
        )

    mean_b = sum(before_scores) / n_b
    mean_a = sum(after_scores) / n_a
    shift = mean_a - mean_b

    # 方差（样本方差，n-1）
    var_b = _sample_var(before_scores, mean_b) if n_b > 1 else 0.0
    var_a = _sample_var(after_scores, mean_a) if n_a > 1 else 0.0

    # Welch t 检验（不假设方差齐性）
    if _HAS_SCIPY and n_b > 1 and n_a > 1 and (var_b + var_a) > 0:
        t_stat, p_value = scipy_stats.ttest_ind(
            after_scores, before_scores, equal_var=False)
        p_value = float(p_value)
    elif n_b > 1 and n_a > 1 and (var_b + var_a) == 0 and abs(shift) > 0:
        # 两组各自零方差但均值不同：差异完全确定，p=0。
        # 原实现一律给 p=1，会把最大可证伪信号误判为不显著。
        p_value = 0.0
    else:
        # 其余退化情形（样本不足或均值也相同）无法判定
        p_value = 1.0

    # Cohen's d（近似，合并标准差）
    pooled_std = math.sqrt((var_b + var_a) / 2) if (var_b + var_a) > 0 else 0.0
    effect_size = abs(shift) / pooled_std if pooled_std > 0 else 0.0

    significant = (p_value < alpha) and (abs(shift) >= mde)

    return InterceptShiftResult(
        shift=shift, p_value=p_value, effect_size=effect_size,
        significant=significant, n_before=n_b, n_after=n_a,
    )


def _sample_var(xs: List[float], mean: float) -> float:
    return sum((x - mean) ** 2 for x in xs) / (len(xs) - 1)
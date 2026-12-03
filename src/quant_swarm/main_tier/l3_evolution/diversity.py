"""
多样性约束（v3.8：加子集级有效秩约束）。

关键变更：
1. 保留 pairwise 相关性（一阶约束）。
2. 新增子集级有效秩 / 条件数约束（高阶约束）。
3. pairwise 防不住"两两相关都低于阈值，但合起来有效秩塌成 1"。
4. 子集级有效秩：协方差矩阵的特征值分布，反映"组合还剩几个独立维度"。
"""
from dataclasses import dataclass
from typing import List, Optional, Dict
import re
import numpy as np

from quant_swarm.main_tier.l3_evolution.factor import Factor


@dataclass
class DiversityVerdict:
    """多样性检查结果。"""
    ok: bool
    reason: str
    constraint: str
    # v3.8 新增：子集级指标
    effective_rank: Optional[float] = None
    condition_number: Optional[float] = None


class DiversityChecker:
    """入池多样性检查（v3.8：加子集级有效秩）。"""

    def __init__(self,
                 min_structural_distance: float = 0.30,
                 max_return_correlation: float = 0.85,
                 min_effective_rank_ratio: float = 0.5,
                 max_condition_number: float = 10.0,
                 family_quota: Optional[Dict[str, int]] = None):
        self.min_structural_distance = min_structural_distance
        self.max_return_correlation = max_return_correlation
        # v3.8 新增
        self.min_effective_rank_ratio = min_effective_rank_ratio
        self.max_condition_number = max_condition_number
        self.family_quota = family_quota or {
            "momentum": 12, "value": 12, "volatility": 12,
            "liquidity": 7, "other": 7,
        }

    @staticmethod
    def structural_distance(code_a: str, code_b: str) -> float:
        """结构距离（AST token Jaccard）。"""
        # 数值字面量归一为占位符：仅调参（20→21）不算结构变化，
        # 否则近重复因子会因一个常数被误判为“结构新颖”。
        ta = set(re.findall(r"[a-zA-Z_]+|\d+", re.sub(r"\d+", "#", code_a)))
        tb = set(re.findall(r"[a-zA-Z_]+|\d+", re.sub(r"\d+", "#", code_b)))
        if not ta or not tb:
            return 1.0
        return 1.0 - len(ta & tb) / len(ta | tb)

    @staticmethod
    def return_correlation(returns_a: np.ndarray,
                           returns_b: np.ndarray) -> float:
        """收益相关性。"""
        if len(returns_a) != len(returns_b) or len(returns_a) < 2:
            return 0.0
        a = np.asarray(returns_a, dtype=float)
        b = np.asarray(returns_b, dtype=float)
        if np.std(a) < 1e-9 or np.std(b) < 1e-9:
            return 0.0
        return float(np.corrcoef(a, b)[0, 1])

    @staticmethod
    def compute_effective_rank(returns_matrix: np.ndarray) -> float:
        """
        计算有效秩（v3.8 新增）。

        returns_matrix：(N, T) N 个因子的收益矩阵
        有效秩 = (sum(λ_i))^2 / sum(λ_i^2)，其中 λ 是协方差矩阵的特征值。
        这是"参与 PCA 的有效维度数"的近似。

        参考：Roy & Vetterli (2007) "The effective rank: A measure of effective dimensionality"
        """
        if returns_matrix.shape[0] < 2:
            return 1.0
        # 协方差矩阵
        cov = np.cov(returns_matrix)
        eigenvalues = np.linalg.eigvalsh(cov)
        eigenvalues = np.maximum(eigenvalues, 1e-12)  # 避免负零
        sum_l = eigenvalues.sum()
        sum_l2 = (eigenvalues ** 2).sum()
        if sum_l2 < 1e-12:
            return 1.0
        return float((sum_l ** 2) / sum_l2)

    @staticmethod
    def compute_condition_number(returns_matrix: np.ndarray) -> float:
        """
        计算条件数（v3.8 新增）。

        条件数 = 最大特征值 / 最小特征值。
        条件数越大，协方差矩阵越"病态"，组合的独立维度越少。
        """
        if returns_matrix.shape[0] < 2:
            return 1.0
        cov = np.cov(returns_matrix)
        eigenvalues = np.linalg.eigvalsh(cov)
        eigenvalues = np.maximum(eigenvalues, 1e-12)
        return float(eigenvalues.max() / eigenvalues.min())

    def check(self, candidate: Factor,
              pool_factors: List[Factor],
              candidate_returns: Optional[np.ndarray] = None,
              pool_returns: Optional[Dict[str, np.ndarray]] = None
              ) -> DiversityVerdict:
        """
        检查候选因子是否可入池。

        三重约束：
        1. 结构距离（AST token Jaccard）
        2. 收益相关性（pairwise，一阶约束）
        3. 子集级有效秩 / 条件数（高阶约束，v3.8 新增）
        """
        # 1) 结构距离
        if pool_factors:
            min_dist = 1.0
            nearest = None
            for ex in pool_factors:
                d = self.structural_distance(candidate.code, ex.code)
                if d < min_dist:
                    min_dist = d
                    nearest = ex
            if min_dist < self.min_structural_distance:
                if (candidate.sharpe or 0) <= (nearest.sharpe or 0) * 1.3:
                    return DiversityVerdict(
                        False,
                        f"与 {nearest.fid} 结构距离 {min_dist:.2f} "
                        f"< {self.min_structural_distance}",
                        "structural",
                    )

        # 2) pairwise 收益相关性
        if candidate_returns is not None and pool_returns:
            for fid, rets in pool_returns.items():
                corr = self.return_correlation(candidate_returns, rets)
                if abs(corr) > self.max_return_correlation:
                    return DiversityVerdict(
                        False,
                        f"与 {fid} 收益相关性 {corr:.2f} "
                        f"> {self.max_return_correlation}",
                        "correlation",
                    )

        # 3) 子集级有效秩 / 条件数（v3.8 新增）
        if candidate_returns is not None and pool_returns:
            # 构造"候选 + 池内"的收益矩阵
            all_returns = [candidate_returns] + list(pool_returns.values())
            n_factors = len(all_returns)
            # 对齐长度
            min_len = min(len(r) for r in all_returns)
            if min_len >= 10 and n_factors >= 2:
                returns_matrix = np.array([r[:min_len] for r in all_returns])
                effective_rank = self.compute_effective_rank(returns_matrix)
                condition_number = self.compute_condition_number(returns_matrix)

                # 有效秩比例
                effective_rank_ratio = effective_rank / n_factors
                if effective_rank_ratio < self.min_effective_rank_ratio:
                    return DiversityVerdict(
                        False,
                        f"子集有效秩比例 {effective_rank_ratio:.2f} "
                        f"< {self.min_effective_rank_ratio}"
                        f"（有效秩 {effective_rank:.1f}/{n_factors}）",
                        "effective_rank",
                        effective_rank=effective_rank,
                        condition_number=condition_number,
                    )
                if condition_number > self.max_condition_number:
                    return DiversityVerdict(
                        False,
                        f"子集条件数 {condition_number:.2f} "
                        f"> {self.max_condition_number}",
                        "condition_number",
                        effective_rank=effective_rank,
                        condition_number=condition_number,
                    )

        return DiversityVerdict(True, "ok", "none")
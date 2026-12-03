"""
入库侧防冗余门（v5.x 接线：把 l3_evolution 的多样性/有效秩从孤岛接入主干）。

背景：
- README 承诺"子集级有效秩""共拥挤拒绝"为多因子筛选核心，但此前的实现
  （`main_tier.l3_evolution.diversity.DiversityChecker`、
   `candidate_tier.c3_plus_crowding.CrowdingGate`）只被 shadow 脚本与测试
  实例化，从未进入 `VaGGate` 的主干入库判定路径（`_l3_elite_pool` 是空桩）。
- 本模块用轻量接口（候选表达式 + 可选收益序列）复用 DiversityChecker 的
  纯静态算法（结构距离 / 收益相关性 / 子集有效秩 / 条件数），
  把它作为 VaGGate 的一道入库侧拒绝理由，避免重复造轮子。

判据（与 l3_evolution.DiversityChecker 完全一致）：
1. 结构距离：候选与池内任一因子 AST token Jaccard 距离 < min_structural_distance
   且候选 Sharpe 不显著更优 → 拒绝（近重复）。
2. 收益相关性：与池内任一因子 |corr| > max_return_correlation → 拒绝（共拥挤）。
3. 子集级有效秩：候选并入池后有效秩比例 < min_effective_rank_ratio → 拒绝。
4. 子集条件数：候选并入池后条件数 > max_condition_number → 拒绝（病态协方差）。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import DIVERSITY_REJECTED

@dataclass
class DiversityVerdict:
    """防冗余审查结论。"""
    ok: bool
    constraint: str = "none"
    reason: str = ""
    effective_rank: Optional[float] = None
    condition_number: Optional[float] = None
    min_structural_distance: float = 0.0
    max_corr: float = 0.0

    def to_dict(self) -> Dict:
        return {
            "ok": self.ok,
            "constraint": self.constraint,
            "reason": self.reason,
            "effective_rank": self.effective_rank,
            "condition_number": self.condition_number,
            "min_structural_distance": self.min_structural_distance,
            "max_corr": self.max_corr,
        }


class DiversityGate:
    """入库侧防冗余门（轻量，复用 DiversityChecker 的纯算法）。"""

    def __init__(self,
                 min_structural_distance: float = 0.30,
                 max_return_correlation: float = 0.85,
                 min_effective_rank_ratio: float = 0.5,
                 max_condition_number: float = 10.0,
                 event_log: Optional[EventLog] = None):
        self.min_structural_distance = min_structural_distance
        self.max_return_correlation = max_return_correlation
        self.min_effective_rank_ratio = min_effective_rank_ratio
        self.max_condition_number = max_condition_number
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def check(self,
              candidate_code: str,
              candidate_returns: Optional[np.ndarray],
              pool_expressions: List[str],
              pool_returns: Optional[Dict[str, np.ndarray]] = None,
              candidate_sharpe: Optional[float] = None,
              pool_sharpes: Optional[Dict[str, float]] = None,
              ) -> DiversityVerdict:
        """对候选因子做入库侧防冗余审查。

        candidate_code：候选表达式；
        candidate_returns：候选收益序列（缺省则跳过相关/有效秩高阶检查）；
        pool_expressions：现有池表达式列表（缺省则只做结构距离之外无法判）；
        pool_returns：{expr: 收益序列}，缺省则跳过收益相关/有效秩；
        candidate_sharpe / pool_sharpes：用于结构距离的"显著更优"豁免。
        """
        from quant_swarm.main_tier.l3_evolution.diversity import DiversityChecker as DC

        pool_expressions = pool_expressions or []
        pool_sharpes = pool_sharpes or {}

        # 1) 结构距离（近重复检测）
        if pool_expressions:
            min_dist = 1.0
            nearest = None
            for ex in pool_expressions:
                if not ex:
                    continue
                d = DC.structural_distance(candidate_code, ex)
                if d < min_dist:
                    min_dist = d
                    nearest = ex
            if min_dist < self.min_structural_distance and nearest is not None:
                # 豁免：候选显著更优（Sharpe 比最近邻高 30% 以上）才放行
                if candidate_sharpe is None:
                    return self._reject(
                        "structural",
                        f"与 {nearest} 结构距离 {min_dist:.2f} "
                        f"< {self.min_structural_distance}",
                        min_dist=min_dist,
                    )
                nearest_sharpe = pool_sharpes.get(nearest, 0.0)
                if candidate_sharpe <= nearest_sharpe * 1.3:
                    return self._reject(
                        "structural",
                        f"与 {nearest} 结构距离 {min_dist:.2f} "
                        f"< {self.min_structural_distance}",
                        min_dist=min_dist,
                    )

        # 2) 收益相关性（共拥挤）
        if (candidate_returns is not None and pool_returns
                and len(candidate_returns) >= 2):
            for ex, rets in pool_returns.items():
                corr = DC.return_correlation(candidate_returns, rets)
                if abs(corr) > self.max_return_correlation:
                    return self._reject(
                        "correlation",
                        f"与 {ex} 收益相关性 {corr:.2f} "
                        f"> {self.max_return_correlation}",
                        max_corr=abs(corr),
                    )

        # 3) 子集级有效秩 / 条件数（高阶约束）
        if (candidate_returns is not None and pool_returns
                and len(candidate_returns) >= 10):
            all_returns = [np.asarray(candidate_returns, dtype=float)]
            all_returns += [np.asarray(r, dtype=float)
                            for r in pool_returns.values()]
            min_len = min(len(r) for r in all_returns)
            n_factors = len(all_returns)
            if min_len >= 10 and n_factors >= 2:
                returns_matrix = np.array([r[:min_len] for r in all_returns])
                effective_rank = DC.compute_effective_rank(returns_matrix)
                condition_number = DC.compute_condition_number(returns_matrix)
                effective_rank_ratio = effective_rank / n_factors
                if effective_rank_ratio < self.min_effective_rank_ratio:
                    return self._reject(
                        "effective_rank",
                        f"子集有效秩比例 {effective_rank_ratio:.2f} "
                        f"< {self.min_effective_rank_ratio} "
                        f"（有效秩 {effective_rank:.1f}/{n_factors}）",
                        effective_rank=effective_rank,
                        condition_number=condition_number,
                    )
                if condition_number > self.max_condition_number:
                    return self._reject(
                        "condition_number",
                        f"子集条件数 {condition_number:.2f} "
                        f"> {self.max_condition_number}",
                        effective_rank=effective_rank,
                        condition_number=condition_number,
                    )

        return DiversityVerdict(ok=True)

    def _reject(self, constraint: str, reason: str,
                effective_rank: Optional[float] = None,
                condition_number: Optional[float] = None,
                min_dist: float = 0.0,
                max_corr: float = 0.0) -> DiversityVerdict:
        verdict = DiversityVerdict(
            ok=False, constraint=constraint, reason=reason,
            effective_rank=effective_rank,
            condition_number=condition_number,
            min_structural_distance=min_dist,
            max_corr=max_corr,
        )
        self.event_log.append(DIVERSITY_REJECTED, verdict.to_dict())
        return verdict

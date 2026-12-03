"""
子集级贪心前向选择（v3.8 新增）。

关键设计：
1. 修复"边际增益顺序依赖"问题。
2. 显式固定贪心顺序（按 fid 排序），保证可复现。
3. 每次选择"使组合 Sharpe 增量最大"的因子。
4. 增量 < 阈值时终止。

与现有 L5 边际增益的区别：
- L5 边际增益是"逐个因子 vs 现有精英池"。
- 本模块是"从 N 个候选中选 K 个最优子集"。
- 两者互补：L5 管"单个因子的准入"，本模块管"子集的联合选择"。
"""
from dataclasses import dataclass, field
from typing import List, Optional, Callable, Dict
import numpy as np

from quant_swarm.main_tier.l3_evolution.factor import Factor
from quant_swarm.core.stats.newey_west import newey_west_t_test
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import SUBSET_SELECTED

@dataclass
class SubsetSelectionResult:
    """子集选择结果。"""
    selected_fids: List[str]
    selection_order: List[str]          # 贪心顺序
    sharpe_progression: List[float]     # 每次加入后的组合 Sharpe
    final_sharpe: float
    n_iterations: int
    terminated_reason: str


class SubsetSelector:
    """
    子集级贪心前向选择。

    用法：
        selector = SubsetSelector(portfolio_sharpe_fn=fn)
        result = selector.select(
            candidates=[f1, f2, f3, ...],
            initial_fids=[],  # 已有精英池
            min_gain=0.02,
            max_size=20,
        )
    """

    def __init__(self,
                 portfolio_sharpe_fn: Callable[[List[str]], float],
                 portfolio_returns_fn: Optional[Callable[[List[str]], np.ndarray]] = None,
                 min_gain: float = 0.02,
                 max_size: int = 20,
                 event_log: Optional[EventLog] = None):
        self.portfolio_sharpe_fn = portfolio_sharpe_fn
        self.portfolio_returns_fn = portfolio_returns_fn
        self.min_gain = min_gain
        self.max_size = max_size
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def select(self, candidates: List[Factor],
               initial_fids: Optional[List[str]] = None,
               candidate_codes: Optional[Dict[str, str]] = None
               ) -> SubsetSelectionResult:
        """
        贪心前向选择。

        candidates：候选因子列表
        initial_fids：已有精英池的 fid
        candidate_codes：{fid: code} 映射（默认用 factor.code）
        """
        initial_fids = initial_fids or []
        if candidate_codes is None:
            candidate_codes = {f.fid: f.code for f in candidates}

        # 显式固定贪心顺序（按 fid 排序），保证可复现
        sorted_candidates = sorted(candidates, key=lambda f: f.fid)

        selected = list(initial_fids)
        selection_order: List[str] = []
        sharpe_progression: List[float] = []

        # 初始组合 Sharpe
        current_sharpe = self.portfolio_sharpe_fn(
            [candidate_codes[f] for f in selected]
        ) if selected else 0.0
        sharpe_progression.append(current_sharpe)

        remaining = list(sorted_candidates)
        iteration = 0
        terminated_reason = "max_size_reached"

        while remaining and len(selected) < self.max_size:
            iteration += 1
            best_gain = -float("inf")
            best_factor = None

            # 评估每个候选加入后的增量
            for f in remaining:
                test_codes = (
                        [candidate_codes[s] for s in selected]
                        + [candidate_codes[f.fid]]
                )
                test_sharpe = self.portfolio_sharpe_fn(test_codes)
                gain = test_sharpe - current_sharpe
                if gain > best_gain:
                    best_gain = gain
                    best_factor = f

            # 增量 < 阈值，终止
            if best_gain < self.min_gain:
                terminated_reason = f"gain {best_gain:.4f} < {self.min_gain}"
                break

            # 加入
            selected.append(best_factor.fid)
            selection_order.append(best_factor.fid)
            current_sharpe = self.portfolio_sharpe_fn(
                [candidate_codes[s] for s in selected]
            )
            sharpe_progression.append(current_sharpe)
            remaining.remove(best_factor)

        result = SubsetSelectionResult(
            selected_fids=selected,
            selection_order=selection_order,
            sharpe_progression=sharpe_progression,
            final_sharpe=current_sharpe,
            n_iterations=iteration,
            terminated_reason=terminated_reason,
        )

        self.event_log.append(SUBSET_SELECTED, {
            "n_candidates": len(candidates),
            "n_selected": len(selected),
            "selection_order": selection_order,
            "final_sharpe": current_sharpe,
            "terminated_reason": terminated_reason,
        })
        return result
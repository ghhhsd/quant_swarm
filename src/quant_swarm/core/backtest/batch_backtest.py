"""
批量回测（v3.1 修正③：多因子共享面板）。

关键设计：
1. 一次回测多个因子，共享面板数据。
2. 向量化：因子值 → 持仓 → 换手 → 成本 → 净收益。
3. 与成本模型对接。
4. 支持 OOS 批次切片。
"""
from dataclasses import dataclass
from typing import List, Optional
import numpy as np

from quant_swarm.core.backtest.panel import PanelData
from quant_swarm.core.backtest.factor_eval import FactorEvaluator
from quant_swarm.core.backtest.positions import PositionBuilder
from quant_swarm.core.backtest.result import FactorBacktestResult, BatchBacktestResult
from quant_swarm.core.backtest.tradable import ensure_tradable_mask
from quant_swarm.core.cost import (
    CostModel, get_scenario, CostScenarioName,
)


class BatchBacktester:
    """批量回测器。"""

    def __init__(self,
                 panel: PanelData,
                 cost_scenario: str = CostScenarioName.BASE.value,
                 long_threshold: float = 1.0,
                 short_threshold: float = -1.0,
                 neutralize_industry: bool = False):
        self.panel = ensure_tradable_mask(panel)
        self.evaluator = FactorEvaluator(panel)
        self.position_builder = PositionBuilder(long_threshold, short_threshold)
        self.neutralize_industry = neutralize_industry
        scenario = get_scenario(cost_scenario)
        self.cost_model = CostModel(scenario)

    def backtest(self, codes: List[str],
                 fids: Optional[List[str]] = None,
                 oos_start: int = 0,
                 oos_end: Optional[int] = None) -> BatchBacktestResult:
        """批量回测。"""
        if fids is None:
            fids = [f"f_{i:03d}" for i in range(len(codes))]
        if oos_end is None:
            oos_end = len(self.panel.dates)

        factor_tensor = self.evaluator.evaluate_batch(codes)
        # v6.23 M2：可选行业中性化（在持仓构造前，因子值层面）
        if self.neutralize_industry and self.panel.industry is not None:
            from quant_swarm.core.backtest.neutralize import (
                industry_neutralize_batch,
            )
            factor_tensor = industry_neutralize_batch(
                factor_tensor, self.panel.industry,
            )
        positions_tensor = self.position_builder.build_batch(
            factor_tensor, mask=self.panel.tradable_mask,
        )
        returns = self.panel.get("returns")

        results = []
        for i, (fid, code) in enumerate(zip(fids, codes)):
            fv = factor_tensor[i]
            pos = positions_tensor[i]

            fv_oos = fv[oos_start:oos_end]
            pos_oos = pos[oos_start:oos_end]
            ret_oos = returns[oos_start:oos_end]

            if len(pos_oos) < 2:
                gross = np.array([0.0])
                turnover = np.array([0.0])
            else:
                gross = (pos_oos[:-1] * ret_oos[1:]).sum(axis=1)
                turnover = np.abs(np.diff(pos_oos, axis=0)).sum(axis=1)

            costs = self.cost_model.compute_costs(pos_oos[1:], turnover)
            net = gross - costs[:len(gross)]

            gross_sharpe = _sharpe(gross)
            net_sharpe = _sharpe(net)
            total_cost = float(np.sum(costs))

            results.append(FactorBacktestResult(
                fid=fid,
                code=code,
                factor_values=fv_oos,
                positions=pos_oos,
                gross_returns=gross,
                net_returns=net,
                turnover=turnover,
                gross_sharpe=gross_sharpe,
                net_sharpe=net_sharpe,
                total_cost=total_cost,
                n_obs=len(gross),
            ))

        return BatchBacktestResult(results=results, n_factors=len(codes))


def _sharpe(returns: np.ndarray) -> float:
    if len(returns) < 2 or np.std(returns) < 1e-9:
        return 0.0
    return float(np.mean(returns) / np.std(returns) * np.sqrt(252))
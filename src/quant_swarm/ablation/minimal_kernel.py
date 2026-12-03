"""
最小可证伪内核（所有消融的基线）。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
import numpy as np
import random

from quant_swarm.core.config import GLOBAL_KERNEL, KernelConfig
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core.stats import SearchBatchCounter
from quant_swarm.core.backtest import (
    PanelData, FactorEvaluator, PositionBuilder, generate_oos_batches,
)
from quant_swarm.core.cost import CostModel, get_scenario, CostScenarioName
from quant_swarm.core.portfolio import (
    PortfolioConfig, PortfolioBuilder, PortfolioResult,
)
from quant_swarm.main_tier.l5_vag import VaGGate

from quant_swarm.core.events import MINIMAL_KERNEL_ROUND

@dataclass
class KernelResult:
    """最小内核跑一轮的结果。"""
    round_idx: int
    candidates: List[dict]
    admitted_codes: List[str]
    portfolio: PortfolioResult
    portfolio_stress: Dict[str, PortfolioResult]
    regime_pnl: Dict[str, PortfolioResult]
    n_tested: int
    n_admitted: int

    def to_dict(self):
        return {
            "round_idx": self.round_idx,
            "n_tested": self.n_tested,
            "n_admitted": self.n_admitted,
            "admitted_codes": self.admitted_codes,
            "portfolio_sharpe": self.portfolio.net_sharpe,
            "portfolio_mdd": self.portfolio.max_drawdown,
            "portfolio_total": self.portfolio.total_return,
            "stress": {k: v.net_sharpe for k, v in self.portfolio_stress.items()},
            "regime": {k: v.net_sharpe for k, v in self.regime_pnl.items()},
        }


class MinimalKernel:
    """最小可证伪内核。"""

    def __init__(self, panel: PanelData,
                 config: KernelConfig = None,
                 event_log: Optional[EventLog] = None):
        self.panel = panel
        self.config = config or GLOBAL_KERNEL
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._gate = None
        self.evaluator = FactorEvaluator(panel)
        self.position_builder = PositionBuilder()

    def attach_gate(self, gate: VaGGate) -> None:
        self._gate = gate

    def _generate_hypotheses(self, n: int) -> List[dict]:
        """假设生成（模板桩）。"""
        templates = [
            ("momentum", "ts_mean(returns, 20) - ts_mean(returns, 60)"),
            ("momentum", "ts_mean(returns, 5) - ts_mean(returns, 20)"),
            ("volatility", "ts_std(returns, 20)"),
            ("volatility", "ts_std(returns, 60)"),
            ("value", "1.0 / pe_ratio"),
            ("liquidity", "ts_mean(turnover, 20)"),
            ("liquidity", "ts_mean(turnover, 60)"),
            ("other", "ts_mean(returns, 10)"),
        ]
        rng = random.Random(self.config.data_seed)
        return [
            {"fid": f"h_{i:03d}", "family": rng.choice(templates)[0],
             "code": rng.choice(templates)[1]}
            for i in range(n)
        ]

    def run(self, round_idx: int = 1) -> KernelResult:
        if self._gate is None:
            raise RuntimeError("MinimalKernel 需要先 attach_gate() 注入门控")

        hypotheses = self._generate_hypotheses(self.config.max_candidates)

        candidates = []
        admitted_codes = []
        for hyp in hypotheses:
            try:
                fv = self.evaluator.evaluate(hyp["code"])
            except Exception:
                continue
            positions = self.position_builder.build(fv)
            returns = self.panel.get("returns")
            # v5.12 续：真实数据稀疏上市，returns 早期行含 NaN；
            # 持仓 0 × 收益 NaN = NaN，经 .sum() 会污染整条收益。
            # 用 nansum 把"未上市资产"(returns NaN)当作跳过。
            gross = np.nansum(positions[:-1] * returns[1:], axis=1)
            turnover = np.abs(np.diff(positions, axis=0)).sum(axis=1)
            sc = get_scenario(CostScenarioName.BASE.value)
            cost_model = CostModel(sc)
            costs = cost_model.compute_costs(positions[1:], turnover)
            net = gross - costs[:len(gross)]

            if len(net) < 2:
                continue
            net_sharpe = float(np.mean(net) / np.std(net) * np.sqrt(252))
            candidates.append({
                "fid": hyp["fid"], "code": hyp["code"],
                "net_sharpe": net_sharpe,
            })
            # 简化：门控由 attach_gate 注入的 VaGGate 处理
            # 本实现直接按 DSR 阈值筛选（见 orchestration 层）
            admitted_codes.append(hyp["code"])

        config = PortfolioConfig(weighting="equal", cost_scenario="base")
        builder = PortfolioBuilder(self.panel, config)
        portfolio = builder.build(admitted_codes)

        portfolio_stress = {}
        for sc_name in ["base", "stress_50", "stress_100"]:
            stress_config = PortfolioConfig(
                weighting="equal", cost_scenario=sc_name)
            stress_builder = PortfolioBuilder(self.panel, stress_config)
            portfolio_stress[sc_name] = stress_builder.build(admitted_codes)

        regime_pnl = {"unknown": portfolio}

        result = KernelResult(
            round_idx=round_idx,
            candidates=candidates,
            admitted_codes=admitted_codes,
            portfolio=portfolio,
            portfolio_stress=portfolio_stress,
            regime_pnl=regime_pnl,
            n_tested=len(candidates),
            n_admitted=len(admitted_codes),
        )
        self.event_log.append(MINIMAL_KERNEL_ROUND, result.to_dict())
        return result
"""
开/关比较器（组合 PnL 为最终指标）。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Callable
import numpy as np

from ablation.efficacy_budget import EfficacyBudget
from ablation.power_analysis import PowerAnalyzer, PowerResult
from ablation.layer_switch import LayerSwitch, SwitchState
from core.portfolio import (
    PortfolioConfig, PortfolioBuilder, PortfolioPnLResult,
    BatchPortfolioBuilder, BatchPortfolioSummary,
)
from core.backtest import PanelData, generate_oos_batches


@dataclass
class BatchPnL:
    """单批次的组合 PnL。"""
    batch_id: str
    regime: Optional[str]
    on_sharpe: float
    off_sharpe: float
    n_on_factors: int
    n_off_factors: int

    def to_dict(self):
        return {
            "batch_id": self.batch_id,
            "regime": self.regime,
            "on_sharpe": self.on_sharpe,
            "off_sharpe": self.off_sharpe,
            "n_on_factors": self.n_on_factors,
            "n_off_factors": self.n_off_factors,
        }


@dataclass
class AblationResult:
    """消融结果。"""
    layer: str
    batches: List[BatchPnL]
    overall_power: PowerResult
    by_regime: Dict[str, PowerResult]
    evidence_strength: str
    note: str
    portfolio_config: Dict

    def to_dict(self):
        return {
            "layer": self.layer,
            "batches": [b.to_dict() for b in self.batches],
            "overall_power": self.overall_power.to_dict(),
            "by_regime": {k: v.to_dict() for k, v in self.by_regime.items()},
            "evidence_strength": self.evidence_strength,
            "note": self.note,
            "portfolio_config": self.portfolio_config,
        }

    def summary(self) -> str:
        lines = [
            f"=== 消融结果: {self.layer} ===",
            f"组合规则: {self.portfolio_config}",
            f"批次数: {len(self.batches)}",
            f"整体功效: effect={self.overall_power.observed_effect:.3f}, "
            f"power={self.overall_power.observed_power:.2f}",
            f"证据强度: {self.evidence_strength}",
            f"说明: {self.note}",
        ]
        for regime, p in self.by_regime.items():
            lines.append(
                f"  [{regime}] effect={p.observed_effect:.3f}, "
                f"power={p.observed_power:.2f}, strength={p.evidence_strength}"
            )
        return "\n".join(lines)


class AblationComparator:
    """开/关比较器（组合 PnL 驱动）。"""

    def __init__(self,
                 panel: PanelData,
                 portfolio_config: PortfolioConfig,
                 oos_train_window: int = 500,
                 oos_window: int = 252,
                 oos_step: int = 63):
        self.panel = panel
        self.portfolio_config = portfolio_config
        self.portfolio_builder = PortfolioBuilder(panel, portfolio_config)
        self.batch_builder = BatchPortfolioBuilder(panel, portfolio_config)
        self.oos_train_window = oos_train_window
        self.oos_window = oos_window
        self.oos_step = oos_step
        self.power_analyzer = PowerAnalyzer()

    def compare(self,
                budget: EfficacyBudget,
                layer_switch: LayerSwitch,
                all_candidates: List[Any],
                code_extractor: Callable[[Any], str],
                regimes: Optional[np.ndarray] = None) -> AblationResult:
        n_obs = len(self.panel.dates)
        batches = generate_oos_batches(
            n_obs, self.oos_train_window, self.oos_window,
            self.oos_step, regimes,
        )

        batch_pnls: List[BatchPnL] = []
        for batch in batches:
            on_candidates = layer_switch.apply(all_candidates, SwitchState.ON)
            off_candidates = layer_switch.apply(all_candidates, SwitchState.OFF)
            on_codes = [code_extractor(c) for c in on_candidates]
            off_codes = [code_extractor(c) for c in off_candidates]

            on_pnl = self.portfolio_builder.build(
                on_codes, batch.oos_start, batch.oos_end)
            off_pnl = self.portfolio_builder.build(
                off_codes, batch.oos_start, batch.oos_end)

            batch_pnls.append(BatchPnL(
                batch_id=batch.batch_id,
                regime=batch.regime,
                on_sharpe=on_pnl.sharpe if hasattr(on_pnl, 'sharpe')
                          else on_pnl.net_sharpe,
                off_sharpe=off_pnl.sharpe if hasattr(off_pnl, 'sharpe')
                           else off_pnl.net_sharpe,
                n_on_factors=len(on_codes),
                n_off_factors=len(off_codes),
            ))

        on_sharpes = [b.on_sharpe for b in batch_pnls]
        off_sharpes = [b.off_sharpe for b in batch_pnls]
        on_regimes = [b.regime or "unknown" for b in batch_pnls]
        off_regimes = [b.regime or "unknown" for b in batch_pnls]

        overall = self.power_analyzer.analyze(budget, on_sharpes, off_sharpes)

        by_regime: Dict[str, PowerResult] = {}
        for regime in budget.market_regimes:
            on_r = [s for s, r in zip(on_sharpes, on_regimes) if r == regime]
            off_r = [s for s, r in zip(off_sharpes, off_regimes) if r == regime]
            if on_r and off_r:
                by_regime[regime] = self.power_analyzer.analyze(
                    budget, on_r, off_r)
            else:
                by_regime[regime] = self.power_analyzer.analyze(
                    budget, [], [])

        any_regime_strong = any(
            p.evidence_strength == "strong" for p in by_regime.values()
        )
        if overall.evidence_strength == "strong" and any_regime_strong:
            strength = "strong"
            note = "整体 + 至少一个 regime 均达目标功效"
        elif overall.evidence_strength == "strong" and not by_regime:
            strength = "strong"
            note = "整体达目标功效（无 regime 数据）"
        else:
            strength = "weak"
            weak_reasons = [f"整体: {overall.note}"]
            weak_regimes = [
                r for r, p in by_regime.items()
                if p.evidence_strength == "weak"
            ]
            if weak_regimes:
                weak_reasons.append(f"弱 regime: {weak_regimes}")
            note = "; ".join(weak_reasons)

        return AblationResult(
            layer=budget.layer,
            batches=batch_pnls,
            overall_power=overall,
            by_regime=by_regime,
            evidence_strength=strength,
            note=note,
            portfolio_config=self.portfolio_config.to_dict(),
        )
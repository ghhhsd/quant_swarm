"""
消融编排器（完整横切层）。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Callable, Any
import numpy as np

from quant_swarm.core.backtest import PanelData, generate_oos_batches
from quant_swarm.core.portfolio import PortfolioConfig
from quant_swarm.ablation.minimal_kernel import MinimalKernel
from quant_swarm.ablation.falsifiable_baseline import (
    FalsifiableBaseline, BaselineBuilder,
)
from quant_swarm.ablation.comparator import AblationComparator, AblationResult
from quant_swarm.ablation.efficacy_budget import EfficacyBudgetRegistry
from quant_swarm.ablation.promotion import PromotionProtocol, PromotionDecision
from quant_swarm.ablation.layer_state import LayerStateRegistry, LayerStatus
from quant_swarm.ablation.layer_switch import LayerSwitch, SwitchState, identity_filter
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import CROSS_CUTTING_REPORT

@dataclass
class LayerAblationReport:
    """单层消融报告。"""
    layer: str
    ablation_result: AblationResult
    promotion_decision: PromotionDecision
    baseline_comparison: Dict[str, Any]

    def to_dict(self):
        return {
            "layer": self.layer,
            "ablation": self.ablation_result.to_dict(),
            "promotion": self.promotion_decision.to_dict(),
            "baseline_comparison": self.baseline_comparison,
        }


@dataclass
class CrossCuttingReport:
    """横切层完整报告。"""
    baseline: FalsifiableBaseline
    layer_reports: List[LayerAblationReport]
    final_states: Dict[str, str]

    def to_dict(self):
        return {
            "baseline": self.baseline.to_dict(),
            "layer_reports": [r.to_dict() for r in self.layer_reports],
            "final_states": self.final_states,
        }

    def summary(self) -> str:
        lines = ["=== 横切层：消融与可证伪基准 ==="]
        lines.append(f"\n基准（最小内核 {self.baseline.n_rounds} 轮）:")
        lines.append(f"  整体 Sharpe: {self.baseline.overall_sharpe_mean:.3f} "
                     f"± {self.baseline.overall_sharpe_std:.3f}")
        for regime, rb in self.baseline.by_regime.items():
            lines.append(f"  [{regime}] Sharpe: {rb.sharpe_mean:.3f} "
                         f"± {rb.sharpe_std:.3f}")
        lines.append("\n层消融结果:")
        for r in self.layer_reports:
            lines.append(f"  {r.layer}:")
            lines.append(f"    证据强度: {r.ablation_result.evidence_strength}")
            lines.append(f"    效应量: {r.ablation_result.overall_power.observed_effect:.3f}")
            lines.append(f"    决策: {r.promotion_decision.action.value}")
            lines.append(f"    理由: {r.promotion_decision.reason}")
        lines.append("\n最终状态:")
        for layer, state in self.final_states.items():
            lines.append(f"  {layer}: {state}")
        return "\n".join(lines)


class AblationOrchestrator:
    """消融编排器。"""

    def __init__(self,
                 panel: PanelData,
                 budget_registry: EfficacyBudgetRegistry,
                 state_registry: LayerStateRegistry,
                 portfolio_config: PortfolioConfig,
                 event_log: Optional[EventLog] = None):
        self.panel = panel
        self.budget_registry = budget_registry
        self.state_registry = state_registry
        self.portfolio_config = portfolio_config
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.comparator = AblationComparator(
            panel=panel, portfolio_config=portfolio_config,
        )
        self.promotion = PromotionProtocol(state_registry, event_log)

    def run(self,
            candidates: List[Dict[str, Any]],
            layer_switches: Dict[str, LayerSwitch],
            code_extractor: Callable[[Dict], str] = lambda c: c["code"],
            regimes: Optional[np.ndarray] = None,
            baseline_rounds: int = 5) -> CrossCuttingReport:
        from quant_swarm.core.config import GLOBAL_KERNEL, GLOBAL_THRESHOLDS
        from quant_swarm.core.threshold_commit import (
            ThresholdCommitter, ThresholdDerivation,
        )
        from quant_swarm.core.stats import SearchBatchCounter
        from quant_swarm.main_tier.l5_vag import VaGGate
        from quant_swarm.main_tier.l0_governance import GovernanceLayer

        # 1) 构建基准（最小内核）
        gov = GovernanceLayer(event_log=self.event_log)
        gov.start_round(budget_n=50, triggered_by="orchestrator")

        def portfolio_sharpe_fn(codes):
            if not codes:
                return 0.0
            builder = self.comparator.portfolio_builder
            result = builder.build(codes)
            return result.net_sharpe

        gate = VaGGate(gov, portfolio_sharpe_fn, event_log=self.event_log)
        kernel = MinimalKernel(self.panel, GLOBAL_KERNEL, self.event_log)
        kernel.attach_gate(gate)
        baseline = BaselineBuilder(kernel, self.event_log).build(baseline_rounds)

        # 2) 对每个候选层跑消融
        layer_reports = []
        for layer_name, switch in layer_switches.items():
            if not self.budget_registry.is_declared(layer_name):
                continue
            budget = self.budget_registry.get(layer_name).budget

            ablation_result = self.comparator.compare(
                budget=budget,
                layer_switch=switch,
                all_candidates=candidates,
                code_extractor=code_extractor,
                regimes=regimes,
            )

            baseline_comparison = {
                "baseline_sharpe_mean": baseline.overall_sharpe_mean,
                "baseline_sharpe_std": baseline.overall_sharpe_std,
                "layer_sharpe_mean": ablation_result.overall_power.observed_effect,
                "delta": ablation_result.overall_power.observed_effect,
            }

            decision = self.promotion.evaluate(ablation_result)

            layer_reports.append(LayerAblationReport(
                layer=layer_name,
                ablation_result=ablation_result,
                promotion_decision=decision,
                baseline_comparison=baseline_comparison,
            ))

        final_states = {
            layer: state.value
            for layer, state in self.state_registry.get_all_states().items()
        }

        report = CrossCuttingReport(
            baseline=baseline,
            layer_reports=layer_reports,
            final_states=final_states,
        )
        self.event_log.append(CROSS_CUTTING_REPORT, report.to_dict())
        return report
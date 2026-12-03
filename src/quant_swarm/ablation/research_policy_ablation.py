"""
ResearchPolicy 的消融（v4.2）。

关键设计：
1. 消融基线不是"人 vs 机器"（不可复现），而是"不同 policy 权重"的对比。
2. 消融必须在冻结的同一 regime 窗口上做，否则比较的是"权重 + 运气"。
3. 对比不同权重配置在组合 PnL 上的差异。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Callable
import numpy as np

from quant_swarm.main_tier.l3_evolution.research_policy import PolicyWeights
from quant_swarm.ablation.efficacy_budget import EfficacyBudget
from quant_swarm.ablation.power_analysis import PowerAnalyzer, PowerResult
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import POLICY_ABLATION_RUN

@dataclass
class PolicyAblationResult:
    """Policy 消融结果。"""
    weight_configs: Dict[str, Dict[str, float]]
    portfolio_sharpes: Dict[str, float]
    best_config: str
    best_sharpe: float
    notes: List[str]


class ResearchPolicyAblation:
    """
    ResearchPolicy 的消融。

    用法：
        ablation = ResearchPolicyAblation(regime_window=(500, 700))
        result = ablation.run(
            weight_configs={"baseline": PolicyWeights(0.4, 0.3, 0.2, 0.1), ...},
            portfolio_sharpe_fn=...,
        )
    """

    def __init__(self, regime_window: tuple,
                 event_log: Optional[EventLog] = None):
        self.regime_window = regime_window  # 冻结的 regime 窗口
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def run(self, weight_configs: Dict[str, PolicyWeights],
            portfolio_sharpe_fn: Callable[[PolicyWeights], float]
            ) -> PolicyAblationResult:
        """
        对每个权重配置，跑组合 Sharpe（**在冻结的 regime 窗口上**）。

        portfolio_sharpe_fn：给定 PolicyWeights，返回组合 Sharpe。
        """
        sharpes: Dict[str, float] = {}
        for name, weights in weight_configs.items():
            sharpe = portfolio_sharpe_fn(weights)
            sharpes[name] = sharpe
            self.event_log.append(POLICY_ABLATION_RUN, {
                "config_name": name,
                "weights_hash": weights.content_hash(),
                "regime_window": list(self.regime_window),
                "portfolio_sharpe": sharpe,
            })

        best_config = max(sharpes, key=sharpes.get)
        result = PolicyAblationResult(
            weight_configs={
                name: {
                    "coverage": w.coverage_weight,
                    "regime": w.regime_match_weight,
                    "capacity": w.capacity_headroom_weight,
                    "decay": w.decay_signal_weight,
                }
                for name, w in weight_configs.items()
            },
            portfolio_sharpes=sharpes,
            best_config=best_config,
            best_sharpe=sharpes[best_config],
            notes=[
                f"冻结 regime 窗口: {self.regime_window}",
                f"最优配置: {best_config} (Sharpe={sharpes[best_config]:.3f})",
            ],
        )
        return result
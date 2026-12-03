"""
可证伪基准（分市场状态的组合 PnL 分布）。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional
import numpy as np

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.ablation.minimal_kernel import KernelResult, MinimalKernel

from quant_swarm.core.events import FALSIFIABLE_BASELINE_BUILT

@dataclass
class RegimeBaseline:
    """单 regime 的基准。"""
    regime: str
    sharpe_mean: float
    sharpe_std: float
    n_samples: int
    sharpes: List[float] = field(default_factory=list)

    def to_dict(self):
        return {
            "regime": self.regime,
            "sharpe_mean": self.sharpe_mean,
            "sharpe_std": self.sharpe_std,
            "n_samples": self.n_samples,
        }


@dataclass
class FalsifiableBaseline:
    """可证伪基准。"""
    n_rounds: int
    overall_sharpe_mean: float
    overall_sharpe_std: float
    by_regime: Dict[str, RegimeBaseline]
    raw_sharpes: List[float] = field(default_factory=list)

    def to_dict(self):
        return {
            "n_rounds": self.n_rounds,
            "overall_sharpe_mean": self.overall_sharpe_mean,
            "overall_sharpe_std": self.overall_sharpe_std,
            "by_regime": {k: v.to_dict() for k, v in self.by_regime.items()},
        }


class BaselineBuilder:
    """可证伪基准构建器。"""

    def __init__(self, kernel: MinimalKernel,
                 event_log: Optional[EventLog] = None):
        self.kernel = kernel
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def build(self, n_rounds: int = 5) -> FalsifiableBaseline:
        overall_sharpes = []
        regime_sharpes: Dict[str, List[float]] = {}

        for r in range(n_rounds):
            result = self.kernel.run(round_idx=r + 1)
            overall_sharpes.append(result.portfolio.net_sharpe)
            for regime, pnl in result.regime_pnl.items():
                regime_sharpes.setdefault(regime, []).append(pnl.net_sharpe)

        by_regime = {}
        for regime, sharpes in regime_sharpes.items():
            by_regime[regime] = RegimeBaseline(
                regime=regime,
                sharpe_mean=float(np.mean(sharpes)),
                sharpe_std=float(np.std(sharpes)),
                n_samples=len(sharpes),
                sharpes=sharpes,
            )

        baseline = FalsifiableBaseline(
            n_rounds=n_rounds,
            overall_sharpe_mean=float(np.mean(overall_sharpes)),
            overall_sharpe_std=float(np.std(overall_sharpes)),
            by_regime=by_regime,
            raw_sharpes=overall_sharpes,
        )
        self.event_log.append(FALSIFIABLE_BASELINE_BUILT,
                              baseline.to_dict())
        return baseline
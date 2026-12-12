"""
因子→收益显式数据流（v4.1）。

关键设计：
1. 把"成本后 → 容量 → 组合权重 → 模拟盘 PnL → 衰减 → 退场"
   做成显式的数据流图。
2. 每一跳都有一个主干（非 shadow）判据和对应的 L0 事件。
3. 这不是新建流水线，而是把现有判据的读取权限打通。

数据流：
    [因子入库]
        ↓
    [成本后 Sharpe] ← EconomicGate（主干）
        ↓
    [容量档位] ← EconomicGate（主干）
        ↓
    [组合权重] ← RegimeAwareWeighting + LifecycleWeight
        ↓
    [模拟盘 PnL] ← PaperTradingStub（桩）
        ↓
    [衰减监控] ← CapacityDecayMonitor + FactorLifecycleManager
        ↓
    [退场] ← FactorLifecycleManager
"""
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any
import numpy as np

from quant_swarm.main_tier.l5_vag.economic_gate import EconomicGate
from quant_swarm.main_tier.l6_skillstore.factor_lifecycle import (
    FactorLifecycleManager, FactorState,
)
from quant_swarm.candidate_tier.c5_5_economic.capacity_decay_monitor import (
    CapacityDecayMonitor,
)
from quant_swarm.core.portfolio.regime_aware_weighting import (
    RegimeAwareWeighting, apply_lifecycle_weights,
)
from quant_swarm.orchestration.paper_trading_stub import PaperTradingStub
from quant_swarm.core.event_log import SqliteEventLog

from quant_swarm.core.events import YIELD_PIPELINE_COMPLETED, YIELD_PIPELINE_REJECTED

@dataclass
class YieldPipelineResult:
    """因子→收益数据流结果。"""
    fid: str
    # 每一跳的结果
    stress_100_sharpe: float = 0.0
    capacity_tier: str = ""
    capacity_utilization: float = 0.0
    weight: float = 0.0
    paper_trading_pnl: float = 0.0
    decay_status: str = ""
    lifecycle_state: str = ""
    weight_multiplier: float = 1.0
    # 最终判定
    admitted: bool = False
    reasons: List[str] = field(default_factory=list)


class FactorYieldPipeline:
    """
    因子→收益数据流。

    用法：
        pipeline = FactorYieldPipeline(
            economic_gate=EconomicGate(panel, event_log=event_log),
            event_log=event_log,
        )
        result = pipeline.run(
            fid="h_001",
            gross_returns=...,
            positions=...,
            turnover=...,
            recent_returns=...,
            current_aum=1e8,
        )
    """

    def __init__(self,
                 economic_gate: Optional[EconomicGate] = None,
                 capacity_monitor: Optional[CapacityDecayMonitor] = None,
                 lifecycle_manager: Optional[FactorLifecycleManager] = None,
                 regime_weighting: Optional[RegimeAwareWeighting] = None,
                 paper_stub: Optional[PaperTradingStub] = None,
                 *, event_log: SqliteEventLog):
        self.event_log = event_log
        # 经济门依赖 panel，必须在组合根显式装配；不得在此隐式造一个空门。
        if economic_gate is None:
            raise ValueError("economic_gate 必须由组合根显式注入（依赖 panel）")
        self.economic_gate = economic_gate
        self.capacity_monitor = capacity_monitor or CapacityDecayMonitor(
            event_log=self.event_log)
        self.lifecycle = lifecycle_manager or FactorLifecycleManager(
            event_log=self.event_log)
        self.regime_weighting = regime_weighting or RegimeAwareWeighting()
        self.paper_stub = paper_stub or PaperTradingStub(
            event_log=self.event_log)
    def run(self, fid: str,
            gross_returns: np.ndarray,
            positions: np.ndarray,
            turnover: np.ndarray,
            recent_returns: np.ndarray,
            current_aum: float,
            signals: Optional[np.ndarray] = None,
            prices: Optional[np.ndarray] = None,
            dates: Optional[List[str]] = None) -> YieldPipelineResult:
        """
        执行数据流。

        每一跳：
        1. 成本后 Sharpe（主干硬门）
        2. 容量档位（主干硬门）
        3. 组合权重（regime-aware + lifecycle）
        4. 模拟盘 PnL（桩）
        5. 衰减监控
        6. 退场判定
        """
        result = YieldPipelineResult(fid=fid)

        # 跳 1-2：经济性硬门
        economic_result = self.economic_gate.evaluate(
            fid=fid,
            gross_returns=gross_returns,
            positions=positions,
            turnover=turnover,
            current_aum=current_aum,
        )
        result.stress_100_sharpe = economic_result.stress_100_sharpe
        result.capacity_tier = economic_result.capacity_tier
        result.capacity_utilization = economic_result.capacity_utilization

        if not economic_result.passed:
            result.admitted = False
            result.reasons = economic_result.reasons
            self.event_log.append(YIELD_PIPELINE_REJECTED, {
                "fid": fid, "stage": "economic",
                "reasons": economic_result.reasons,
            })
            return result

        # 跳 3：组合权重（regime-aware）
        base_weight = 1.0  # 单因子时权重为 1
        lifecycle_mult = self.lifecycle.get_weight_multiplier(fid)
        result.weight = base_weight * lifecycle_mult
        result.weight_multiplier = lifecycle_mult

        # 跳 4：模拟盘 PnL（桩）
        paper_pnl = 0.0
        if (signals is not None and prices is not None and dates is not None):
            paper_result = self.paper_stub.run(
                fid=fid, signals=signals, prices=prices, dates=dates,
            )
            paper_pnl = paper_result.total_pnl
        result.paper_trading_pnl = paper_pnl

        # 跳 5：衰减监控（容量衰减 + 生命周期）
        capacity_result = self.capacity_monitor.check(
            fid=fid,
            recent_returns=recent_returns,
            current_aum=current_aum,
        )
        result.decay_status = capacity_result.status

        # 更新生命周期状态（用样本外收益驱动）
        oos_sharpe = economic_result.stress_100_sharpe
        oos_ic = float(np.mean(recent_returns)) if len(recent_returns) > 0 else 0.0
        lifecycle_record = self.lifecycle.update_state(
            fid=fid,
            oos_sharpe=oos_sharpe,
            oos_ic=oos_ic,
            capacity_status=capacity_result.status,
        )
        result.lifecycle_state = lifecycle_record.current_state.value

        # 跳 6：退场判定
        if lifecycle_record.current_state == FactorState.RETIRED:
            result.admitted = False
            result.reasons.append(f"因子已退场: {lifecycle_record.reason}")
        elif lifecycle_record.current_state == FactorState.DOWNWEIGHT:
            result.admitted = True
            result.reasons.append(f"因子降权: {lifecycle_record.reason}")
        else:
            result.admitted = True

        self.event_log.append(YIELD_PIPELINE_COMPLETED, {
            "fid": fid,
            "admitted": result.admitted,
            "stress_100_sharpe": result.stress_100_sharpe,
            "capacity_tier": result.capacity_tier,
            "weight": result.weight,
            "paper_trading_pnl": result.paper_trading_pnl,
            "decay_status": result.decay_status,
            "lifecycle_state": result.lifecycle_state,
        })
        return result
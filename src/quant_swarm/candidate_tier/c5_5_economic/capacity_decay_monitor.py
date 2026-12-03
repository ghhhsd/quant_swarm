"""
容量衰减监控（v4.1：表现衰减与容量衰减分开测）。

关键设计：
1. 表现衰减：因子 IC 下滑（alpha 死了）。
2. 容量衰减：容量收缩（alpha 还在，但装不下钱了）。
3. "表现还没衰减、但容量已归零"是实盘最常见的死法。
4. 容量随滚动流动性 / 拥挤度重估，不是一次性标定。

为什么需要：
- 架构把"衰减"只挂在表现衰减上，而容量衰减是另一回事。
- 一个因子 IC 可能还在（alpha 没死），但容量已满
  （再多钱就跑不出超额）。
- "表现还没衰减、但容量已归零"是实盘最常见的死法。
"""
from dataclasses import dataclass
from typing import Optional, List, Dict
import numpy as np

from quant_swarm.core.cost.capacity import (
    CapacityEstimator, CapacityTier, TIER_MONITOR_FREQUENCY_DAYS,
)
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import CAPACITY_DECAY_EVENT

@dataclass
class CapacityDecayResult:
    """容量衰减结果。"""
    fid: str
    current_capacity_aum: float
    previous_capacity_aum: float
    capacity_decay_rate: float      # 容量收缩速率
    capacity_utilization: float     # 当前 AUM / 当前容量
    status: str                     # "healthy" / "watch" / "decaying" / "retired"
    reason: str


class CapacityDecayMonitor:
    """
    容量衰减监控。

    用法：
        monitor = CapacityDecayMonitor()
        result = monitor.check(
            fid="h_001",
            recent_returns=...,
            current_aum=1e8,
        )
    """

    def __init__(self,
                 capacity_decay_threshold: float = 0.2,  # 20% 收缩
                 capacity_util_threshold: float = 0.8,
                 event_log: Optional[EventLog] = None):
        self.capacity_decay_threshold = capacity_decay_threshold
        self.capacity_util_threshold = capacity_util_threshold
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._previous_capacity: Dict[str, float] = {}
        self.estimator = CapacityEstimator(min_sharpe_threshold=0.3)

    def check(self, fid: str,
              recent_returns: np.ndarray,
              current_aum: float,
              liquidity_proxy: Optional[float] = None) -> CapacityDecayResult:
        """
        检查容量衰减。

        recent_returns：最近的组合收益序列
        current_aum：当前资金规模
        liquidity_proxy：市场流动性代理（如换手率 90 分位）
        """
        if len(recent_returns) < 20:
            return CapacityDecayResult(
                fid=fid, current_capacity_aum=0.0, previous_capacity_aum=0.0,
                capacity_decay_rate=0.0, capacity_utilization=0.0,
                status="healthy", reason="样本不足",
            )

        # 1) 当前容量估计
        sharpe = float(np.mean(recent_returns)
                       / (np.std(recent_returns) + 1e-9) * np.sqrt(252))
        capacity_report = self.estimator.estimate(sharpe)
        current_capacity = capacity_report.max_capacity_aum

        # 2) 容量衰减率
        previous_capacity = self._previous_capacity.get(fid, current_capacity)
        if previous_capacity > 0:
            decay_rate = (previous_capacity - current_capacity) / previous_capacity
        else:
            decay_rate = 0.0
        self._previous_capacity[fid] = current_capacity

        # 3) 容量利用率
        utilization = current_aum / current_capacity if current_capacity > 0 else 1.0

        # 4) 判定
        if decay_rate >= self.capacity_decay_threshold:
            status = "decaying"
            reason = f"容量收缩 {decay_rate:.2%} >= {self.capacity_decay_threshold:.2%}"
        elif utilization >= self.capacity_util_threshold:
            status = "watch"
            reason = (f"容量利用率 {utilization:.2f} >= "
                      f"{self.capacity_util_threshold}（alpha 还在但容量已满）")
        elif capacity_report.tier == CapacityTier.TIER_REJECT:
            status = "retired"
            reason = f"容量档位 REJECT"
        else:
            status = "healthy"
            reason = "ok"

        result = CapacityDecayResult(
            fid=fid,
            current_capacity_aum=current_capacity,
            previous_capacity_aum=previous_capacity,
            capacity_decay_rate=decay_rate,
            capacity_utilization=utilization,
            status=status,
            reason=reason,
        )

        if status in ("decaying", "retired"):
            self.event_log.append(CAPACITY_DECAY_EVENT, {
                "fid": fid, "status": status,
                "decay_rate": decay_rate,
                "utilization": utilization,
                "reason": reason,
            })
        return result
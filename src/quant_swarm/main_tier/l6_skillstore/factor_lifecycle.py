"""
因子生命周期状态机（v4.1：从"有进无出"到"有进有出"）。

关键设计：
1. 状态机：active → watch → decaying → downweight → retired
2. 退出依据是样本外/模拟盘收益衰减（不是回测 IC）。
3. 退场事件进 L0 事实层，和晋升事件对称记录谱系。
4. 每个状态转移有明确的判据。

为什么需要：
- 架构有严密的"晋升"，没有因子级的"退出"。
- 市场 regime 切换、因子拥挤、alpha 衰减，这些正是让
  一个曾通过门控的因子变成负贡献的时刻。
- 架构有"衰减监控"，但衰减监控触发什么动作？没写。
- 没有这条退场机，生命周期就是单向阀：池子只进不出，
  迟早塞满"当年通过、如今已死"的因子。
"""
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Optional
import time

from core.event_log import EventLog, GLOBAL_EVENT_LOG


class FactorState(str, Enum):
    """因子生命周期状态。"""
    ACTIVE = "active"           # 活跃：正常贡献收益
    WATCH = "watch"             # 观察：表现略差，需关注
    DECAYING = "decaying"       # 衰减：样本外收益显著下滑
    DOWNWEIGHT = "downweight"   # 降权：权重降低但不完全退出
    RETIRED = "retired"         # 退场：完全退出组合


# 状态转移判据（样本外收益衰减驱动）
STATE_TRANSITIONS = {
    FactorState.ACTIVE: FactorState.WATCH,
    FactorState.WATCH: FactorState.DECAYING,
    FactorState.DECAYING: FactorState.DOWNWEIGHT,
    FactorState.DOWNWEIGHT: FactorState.RETIRED,
}


@dataclass
class FactorLifecycleRecord:
    """因子生命周期记录。"""
    fid: str
    current_state: FactorState
    previous_state: Optional[FactorState]
    state_since: float
    oos_sharpe: float             # 样本外 Sharpe
    oos_ic: float                 # 样本外 IC
    capacity_status: str          # 容量状态
    weight_multiplier: float      # 权重乘数（downweight 时 < 1）
    reason: str
    history: List[Dict] = None

    def to_dict(self):
        return {
            "fid": self.fid,
            "current_state": self.current_state.value,
            "previous_state": (self.previous_state.value
                               if self.previous_state else None),
            "state_since": self.state_since,
            "oos_sharpe": self.oos_sharpe,
            "oos_ic": self.oos_ic,
            "capacity_status": self.capacity_status,
            "weight_multiplier": self.weight_multiplier,
            "reason": self.reason,
            "history": self.history or [],
        }


class FactorLifecycleManager:
    """
    因子生命周期管理器。

    用法：
        manager = FactorLifecycleManager()
        record = manager.update_state(
            fid="h_001",
            oos_sharpe=0.15,     # 样本外 Sharpe
            oos_ic=0.01,          # 样本外 IC
            capacity_status="watch",
        )
    """

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._states: Dict[str, FactorLifecycleRecord] = {}

    def register(self, fid: str) -> None:
        """注册因子（初始为 active）。"""
        if fid in self._states:
            return
        record = FactorLifecycleRecord(
            fid=fid,
            current_state=FactorState.ACTIVE,
            previous_state=None,
            state_since=time.time(),
            oos_sharpe=0.0,
            oos_ic=0.0,
            capacity_status="healthy",
            weight_multiplier=1.0,
            reason="initial",
            history=[],
        )
        self._states[fid] = record

    def update_state(self, fid: str,
                     oos_sharpe: float,
                     oos_ic: float,
                     capacity_status: str = "healthy") -> FactorLifecycleRecord:
        """
        更新因子状态。

        判据（全部基于样本外收益衰减）：
        - active → watch：oos_sharpe < 0.3 或 oos_ic < 0.02
        - watch → decaying：oos_sharpe < 0.1 或 oos_ic < 0.005
        - decaying → downweight：连续 3 次检查都是 decaying
        - downweight → retired：oos_sharpe < 0 或容量 REJECT
        """
        if fid not in self._states:
            self.register(fid)

        record = self._states[fid]
        old_state = record.current_state

        # 判定新状态
        new_state = old_state
        weight_multiplier = record.weight_multiplier

        if old_state == FactorState.ACTIVE:
            if oos_sharpe < 0.3 or oos_ic < 0.02:
                new_state = FactorState.WATCH
                reason = f"oos_sharpe={oos_sharpe:.2f}, oos_ic={oos_ic:.3f}"

        elif old_state == FactorState.WATCH:
            if oos_sharpe < 0.1 or oos_ic < 0.005:
                new_state = FactorState.DECAYING
                reason = f"oos_sharpe={oos_sharpe:.2f}, oos_ic={oos_ic:.3f}"

        elif old_state == FactorState.DECAYING:
            # 连续 3 次 decaying 才降权
            recent_decaying = sum(
                1 for h in (record.history or [])[-3:]
                if h.get("state") == "decaying"
            )
            if recent_decaying >= 2:
                new_state = FactorState.DOWNWEIGHT
                weight_multiplier = 0.5
                reason = "连续 3 次 decaying"

        elif old_state == FactorState.DOWNWEIGHT:
            if oos_sharpe < 0 or capacity_status == "retired":
                new_state = FactorState.RETIRED
                weight_multiplier = 0.0
                reason = f"oos_sharpe={oos_sharpe:.2f}, capacity={capacity_status}"

        # 容量衰减驱动的独立降权
        if capacity_status == "watch" and weight_multiplier > 0.7:
            weight_multiplier = 0.7
        elif capacity_status == "decaying" and weight_multiplier > 0.5:
            weight_multiplier = 0.5

        # 记录历史
        if new_state != old_state:
            record.history.append({
                "state": new_state.value,
                "timestamp": time.time(),
                "oos_sharpe": oos_sharpe,
                "oos_ic": oos_ic,
                "capacity_status": capacity_status,
            })
            record.previous_state = old_state
            record.current_state = new_state
            record.state_since = time.time()

            # 写事件（和晋升事件对称）
            self.event_log.append("factor_state_transition", {
                "fid": fid,
                "from_state": old_state.value,
                "to_state": new_state.value,
                "oos_sharpe": oos_sharpe,
                "oos_ic": oos_ic,
                "capacity_status": capacity_status,
                "reason": reason if 'reason' in dir() else "",
            })

        # 更新 record
        record.oos_sharpe = oos_sharpe
        record.oos_ic = oos_ic
        record.capacity_status = capacity_status
        record.weight_multiplier = weight_multiplier

        return record

    def get_state(self, fid: str) -> Optional[FactorState]:
        record = self._states.get(fid)
        return record.current_state if record else None

    def get_weight_multiplier(self, fid: str) -> float:
        record = self._states.get(fid)
        return record.weight_multiplier if record else 1.0

    def get_active_factors(self) -> List[str]:
        return [fid for fid, r in self._states.items()
                if r.current_state != FactorState.RETIRED]

    def get_retired_factors(self) -> List[str]:
        return [fid for fid, r in self._states.items()
                if r.current_state == FactorState.RETIRED]
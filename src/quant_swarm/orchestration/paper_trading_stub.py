"""
Paper-trading 桩（v4.1：真前向的起点）。

关键设计：
1. 区分 walk-forward 回测（历史数据再回测）与模拟盘（真实窗口前向）。
2. 当前是"桩"——它模拟"持仓 → 成本 → 真实窗口 PnL"的流程，
   但数据仍是历史数据。
3. 它的价值在于"把流程跑通"，而不是"产生真实收益"。
4. 未来接真实 broker API 时，替换这个桩即可。

为什么需要：
- C6 慢环的"前向验证"是伪前向：拿未来窗口的历史数据再回测一遍，
  仍然在历史数据里、仍然读得到因子的历史值。
- 它防的是"样本内过拟合"，防不了"实盘执行落差"和
  "regime 已切换但数据还没更新"。
- 真正的"实际收益验证"是模拟盘/实盘实时跑，而这在架构里不存在。
- 本桩先用历史数据模拟"持仓 → 成本 → PnL"的流程，
  哪怕不是真实收益，也比用 walk-forward 冒充"前向"诚实。
"""
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any
import numpy as np
import time

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import PAPER_TRADING_COMPLETED

@dataclass
class PaperTrade:
    """单笔纸面交易。"""
    fid: str
    entry_date: str
    entry_price: float
    exit_date: Optional[str] = None
    exit_price: Optional[float] = None
    pnl: float = 0.0
    cost: float = 0.0


@dataclass
class PaperTradingResult:
    """Paper-trading 结果。"""
    fid: str
    total_pnl: float
    n_trades: int
    win_rate: float
    avg_pnl_per_trade: float
    total_cost: float
    is_real: bool = False  # 标记"是否真实收益"
    note: str = "桩：基于历史数据模拟，非真实现金 PnL"


class PaperTradingStub:
    """
    Paper-trading 桩。

    用法：
        stub = PaperTradingStub()
        result = stub.run(
            fid="h_001",
            signals=...,  # 每日信号
            prices=...,   # 每日价格
            n_days=20,    # 模拟窗口
        )
    """

    def __init__(self,
                 initial_capital: float = 1e7,
                 commission_bps: float = 5.0,
                 event_log: Optional[EventLog] = None):
        self.initial_capital = initial_capital
        self.commission_bps = commission_bps
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def run(self, fid: str,
            signals: np.ndarray,
            prices: np.ndarray,
            dates: List[str],
            n_days: int = 20) -> PaperTradingResult:
        """
        模拟交易。

        signals：(T,) 每日信号（+1 做多，-1 做空，0 空仓）
        prices：(T,) 每日价格
        """
        n = min(len(signals), len(prices), len(dates))
        if n < 2:
            return PaperTradingResult(
                fid=fid, total_pnl=0.0, n_trades=0, win_rate=0.0,
                avg_pnl_per_trade=0.0, total_cost=0.0, is_real=False,
            )

        trades: List[PaperTrade] = []
        total_cost = 0.0
        current_position = 0.0
        entry_price = 0.0
        entry_date = ""

        for t in range(n - 1):
            sig = signals[t]
            price = prices[t]
            next_price = prices[t + 1]

            # 平仓
            if current_position != 0 and sig != current_position:
                if entry_price > 0:
                    pnl = current_position * (price - entry_price) / entry_price
                    cost = self.commission_bps / 1e4 * abs(current_position)
                    total_cost += cost
                    trades.append(PaperTrade(
                        fid=fid, entry_date=entry_date, entry_price=entry_price,
                        exit_date=dates[t], exit_price=price,
                        pnl=pnl - cost, cost=cost,
                    ))
                current_position = 0
                entry_price = 0

            # 开仓
            if current_position == 0 and sig != 0:
                current_position = sig
                entry_price = price
                entry_date = dates[t]

        total_pnl = sum(t.pnl for t in trades)
        win_rate = (sum(1 for t in trades if t.pnl > 0) / len(trades)
                    if trades else 0.0)
        avg_pnl = total_pnl / len(trades) if trades else 0.0

        result = PaperTradingResult(
            fid=fid, total_pnl=total_pnl, n_trades=len(trades),
            win_rate=win_rate, avg_pnl_per_trade=avg_pnl,
            total_cost=total_cost, is_real=False,
        )

        self.event_log.append(PAPER_TRADING_COMPLETED, {
            "fid": fid, "total_pnl": total_pnl,
            "n_trades": len(trades), "is_real": False,
        })
        return result
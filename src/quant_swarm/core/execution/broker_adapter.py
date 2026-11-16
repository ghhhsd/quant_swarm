"""实盘执行（v5.1：ManualFillAdapter 零依赖起步）。

关键设计：
1. BrokerAdapter 抽象，ManualFillAdapter 零依赖实现
2. 订单状态机：PENDING → SUBMITTED → FILLED/REJECTED
3. 记录执行偏差（signal_price vs fill_price）
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional
import time
import uuid


class OrderState(str, Enum):
    """订单状态。"""
    PENDING = "pending"
    SUBMITTED = "submitted"
    PARTIAL = "partial"
    FILLED = "filled"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


@dataclass
class Order:
    """订单。"""
    order_id: str
    asset: str
    side: str          # "buy" / "sell"
    quantity: float
    signal_price: float
    state: OrderState = OrderState.PENDING
    created_at: float = 0.0

    @staticmethod
    def create(asset: str, side: str, quantity: float,
               signal_price: float) -> "Order":
        return Order(
            order_id=f"ord_{uuid.uuid4().hex[:10]}",
            asset=asset, side=side, quantity=quantity,
            signal_price=signal_price,
            state=OrderState.PENDING,
            created_at=time.time(),
        )


@dataclass
class Fill:
    """成交。"""
    order_id: str
    fill_price: float
    fill_qty: float
    timestamp: float
    # 执行偏差 = (fill_price - signal_price) / signal_price
    execution_deviation: float = 0.0


@dataclass
class Position:
    """持仓。"""
    asset: str
    quantity: float
    avg_price: float


@dataclass
class OrderResult:
    """订单结果。"""
    order_id: str
    ok: bool
    reason: Optional[str] = None


class BrokerAdapter(ABC):
    """券商适配器抽象。"""

    @abstractmethod
    def submit_order(self, order: Order) -> OrderResult:
        ...

    @abstractmethod
    def get_positions(self) -> List[Position]:
        ...

    @abstractmethod
    def get_fills(self, since: float = 0.0) -> List[Fill]:
        ...


class ManualFillAdapter(BrokerAdapter):
    """
    手动回填适配器（零依赖起步）。

    流程：
    1. 系统出单 → 生成订单 CSV
    2. 人工在同花顺下单
    3. 收盘后回填成交
    4. 系统记录执行偏差
    """

    def __init__(self):
        self._orders: List[Order] = []
        self._fills: List[Fill] = []
        self._positions: List[Position] = []

    def submit_order(self, order: Order) -> OrderResult:
        order.state = OrderState.SUBMITTED
        self._orders.append(order)
        return OrderResult(order_id=order.order_id, ok=True)

    def record_fill(self, order_id: str, fill_price: float,
                    fill_qty: float) -> Fill:
        """人工回填成交。"""
        order = next((o for o in self._orders if o.order_id == order_id), None)
        if order is None:
            raise ValueError(f"订单 {order_id} 不存在")
        deviation = ((fill_price - order.signal_price)
                     / (order.signal_price + 1e-9))
        fill = Fill(
            order_id=order_id,
            fill_price=fill_price,
            fill_qty=fill_qty,
            timestamp=time.time(),
            execution_deviation=deviation,
        )
        self._fills.append(fill)
        order.state = OrderState.FILLED
        return fill

    def get_positions(self) -> List[Position]:
        return list(self._positions)

    def get_fills(self, since: float = 0.0) -> List[Fill]:
        return [f for f in self._fills if f.timestamp >= since]
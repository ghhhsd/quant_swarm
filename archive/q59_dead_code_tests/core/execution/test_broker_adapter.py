"""BrokerAdapter 测试。

覆盖：
1. 提交订单
2. 回填成交
3. 执行偏差计算
4. 查询成交
"""
import pytest

from quant_swarm.core.execution import ManualFillAdapter, Order, OrderState


def test_submit_order():
    """提交订单。"""
    adapter = ManualFillAdapter()
    order = Order.create("A001", "buy", 100, 10.0)
    result = adapter.submit_order(order)
    assert result.ok
    assert order.state == OrderState.SUBMITTED


def test_record_fill():
    """回填成交。"""
    adapter = ManualFillAdapter()
    order = Order.create("A001", "buy", 100, 10.0)
    adapter.submit_order(order)
    fill = adapter.record_fill(order.order_id, fill_price=10.05,
                               fill_qty=100)
    assert fill.fill_price == 10.05
    assert order.state == OrderState.FILLED


def test_execution_deviation():
    """执行偏差计算。"""
    adapter = ManualFillAdapter()
    order = Order.create("A001", "buy", 100, 10.0)
    adapter.submit_order(order)
    fill = adapter.record_fill(order.order_id, 10.1, 100)
    # 偏差 = (10.1 - 10.0) / 10.0 = 0.01
    assert abs(fill.execution_deviation - 0.01) < 1e-9


def test_get_fills():
    """查询成交。"""
    adapter = ManualFillAdapter()
    order1 = Order.create("A001", "buy", 100, 10.0)
    order2 = Order.create("A002", "sell", 50, 20.0)
    adapter.submit_order(order1)
    adapter.submit_order(order2)
    adapter.record_fill(order1.order_id, 10.05, 100)
    adapter.record_fill(order2.order_id, 19.95, 50)
    fills = adapter.get_fills()
    assert len(fills) == 2


def test_record_fill_nonexistent_order():
    """回填不存在的订单抛异常。"""
    adapter = ManualFillAdapter()
    with pytest.raises(ValueError):
        adapter.record_fill("nonexistent", 10.0, 100)
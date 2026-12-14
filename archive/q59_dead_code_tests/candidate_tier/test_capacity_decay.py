"""容量衰减监控测试。"""
import pytest
import numpy as np
from quant_swarm.candidate_tier.c5_5_economic.capacity_decay_monitor import (
    CapacityDecayMonitor,
)
from quant_swarm.core.event_log import SqliteEventLog


def test_capacity_healthy(tmp_path):
    """容量健康。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    monitor = CapacityDecayMonitor(event_log=log)
    rng = np.random.default_rng(42)
    returns = rng.normal(0.002, 0.01, 100)
    result = monitor.check("f1", returns, current_aum=1e6)
    assert result.status in ("healthy", "watch")


def test_capacity_reject(tmp_path):
    """容量不足被拒。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    monitor = CapacityDecayMonitor(event_log=log)
    rng = np.random.default_rng(42)
    returns = rng.normal(-0.001, 0.01, 100)  # 负收益
    result = monitor.check("f1", returns, current_aum=1e6)
    assert result.status in ("decaying", "retired", "watch")


def test_capacity_utilization_watch(tmp_path):
    """容量利用率超标 → watch。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    monitor = CapacityDecayMonitor(
        capacity_util_threshold=0.5, event_log=log,
    )
    rng = np.random.default_rng(42)
    returns = rng.normal(0.002, 0.01, 100)
    # 巨大 AUM 触发利用率超标
    result = monitor.check("f1", returns, current_aum=1e12)
    assert result.capacity_utilization >= 0.5
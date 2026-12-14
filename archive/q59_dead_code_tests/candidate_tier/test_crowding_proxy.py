"""因子拥挤代理测试。"""
import pytest
import numpy as np
from quant_swarm.candidate_tier.c3_plus_crowding.external_proxy import (
    ExternalProxyExtractor,
)


def test_factor_crowding_proxy_corr_rise():
    """相关性上升被检测。"""
    rng = np.random.default_rng(42)
    n = 252
    other = rng.normal(0, 0.01, (5, n))
    # 因子收益在近期与 other 相关
    factor = other[0] * 0.8 + rng.normal(0, 0.005, n)
    extractor = ExternalProxyExtractor()
    proxies = extractor._factor_crowding_proxy(factor, other)
    assert "corr_rise" in proxies


def test_factor_crowding_proxy_drawdown_cluster():
    """回撤聚集被检测。"""
    rng = np.random.default_rng(42)
    n = 100
    other = rng.normal(-0.001, 0.01, (5, n))  # 其他因子都在回撤
    factor = rng.normal(-0.001, 0.01, n)
    extractor = ExternalProxyExtractor()
    proxies = extractor._factor_crowding_proxy(factor, other)
    assert "drawdown_cluster" in proxies
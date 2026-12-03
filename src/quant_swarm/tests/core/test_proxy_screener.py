"""代理打分级联测试。"""
import pytest
from quant_swarm.main_tier.l5_vag.proxy_screener import (
    ProxyScreener, CascadeStage,
)


def test_cold_start_stage():
    """冷启动阶段。"""
    screener = ProxyScreener()
    assert screener.detect_stage() == CascadeStage.COLD_START


def test_dedup_reject():
    """去重命中被拒。"""
    screener = ProxyScreener(dedup_threshold=0.3)
    known = ["ts_mean(returns, 20) - ts_mean(returns, 60)"]
    result = screener.screen(
        hid="h_001", code="ts_mean(returns, 20) - ts_mean(returns, 60)",
        known_codes=known,
    )
    assert not result.passed
    assert "去重" in result.reason


def test_subsample_ic_reject():
    """子样本 IC 太低被拒。"""
    screener = ProxyScreener(min_subsample_ic=0.05)
    result = screener.screen(
        hid="h_001", code="ts_std(returns, 20)",
        known_codes=[],
        subsample_ic_fn=lambda code: 0.01,
    )
    assert not result.passed
    assert "子样本 IC" in result.reason


def test_subsample_ic_pass():
    """子样本 IC 足够通过。"""
    screener = ProxyScreener(min_subsample_ic=0.01)
    result = screener.screen(
        hid="h_001", code="ts_std(returns, 20)",
        known_codes=[],
        subsample_ic_fn=lambda code: 0.05,
    )
    assert result.passed


def test_train_classifier():
    """训练分类器。"""
    screener = ProxyScreener(min_samples_for_classifier=10)
    samples = [
        {"family": "momentum", "regime": "bull", "alpha": True}
        for _ in range(10)
    ]
    screener.train_classifier(samples)
    assert screener._classifier is not None


def test_warm_stage_after_training():
    """训练后进入 WARM/MATURE 阶段。"""
    screener = ProxyScreener(min_samples_for_classifier=10)
    samples = [
        {"family": "momentum", "regime": "bull", "alpha": True}
        for _ in range(10)
    ]
    screener.train_classifier(samples)
    stage = screener.detect_stage()
    assert stage in (CascadeStage.WARM, CascadeStage.MATURE)
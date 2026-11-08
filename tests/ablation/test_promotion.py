"""
晋升/降级协议测试。
"""
import pytest

from ablation import (
    EfficacyBudget, MarketRegime, PowerResult,
    AblationResult, BatchPnL,
    LayerStatus, TransitionAction, LayerStateRegistry, PromotionProtocol,
    PortfolioConfig,
)
from core.event_log import EventLog


def _make_registry(tmp_path):
    log = EventLog(str(tmp_path / "events.jsonl"))
    return LayerStateRegistry(log), log


def _make_power_result(layer, effect, power, strength):
    return PowerResult(
        layer=layer, observed_effect=effect, observed_power=power,
        target_power=0.80, n_obs_used=1000,
        available_batches=20, required_batches=4,
        evidence_strength=strength, note="test",
    )


def _make_ablation_result(layer, effect, strength):
    power = _make_power_result(
        layer, effect, 0.85 if strength == "strong" else 0.5, strength)
    return AblationResult(
        layer=layer, batches=[], overall_power=power,
        by_regime={}, evidence_strength=strength,
        note="test", portfolio_config={"weighting": "equal"},
    )


def test_promote_strong_positive(tmp_path):
    registry, log = _make_registry(tmp_path)
    registry.register("C5.5", LayerStatus.CANDIDATE)
    protocol = PromotionProtocol(registry, log)
    result = _make_ablation_result("C5.5", effect=0.20, strength="strong")
    decision = protocol.evaluate(result)
    assert decision.action == TransitionAction.PROMOTE
    assert registry.get_state("C5.5") == LayerStatus.MAIN


def test_demote_strong_negative(tmp_path):
    registry, log = _make_registry(tmp_path)
    registry.register("L_old", LayerStatus.MAIN)
    protocol = PromotionProtocol(registry, log)
    result = _make_ablation_result("L_old", effect=-0.20, strength="strong")
    decision = protocol.evaluate(result)
    assert decision.action == TransitionAction.DEMOTE


def test_keep_candidate_weak(tmp_path):
    registry, log = _make_registry(tmp_path)
    registry.register("C1.5", LayerStatus.CANDIDATE)
    protocol = PromotionProtocol(registry, log)
    result = _make_ablation_result("C1.5", effect=0.03, strength="weak")
    decision = protocol.evaluate(result)
    assert decision.action == TransitionAction.KEEP_CANDIDATE


def test_promote_then_demote(tmp_path):
    registry, log = _make_registry(tmp_path)
    registry.register("C5.5", LayerStatus.CANDIDATE)
    protocol = PromotionProtocol(registry, log)

    protocol.evaluate(_make_ablation_result("C5.5", 0.20, "strong"))
    assert registry.get_state("C5.5") == LayerStatus.MAIN

    protocol.evaluate(_make_ablation_result("C5.5", -0.20, "strong"))
    assert registry.get_state("C5.5") == LayerStatus.CANDIDATE

    history = registry.get_history("C5.5")
    assert len(history) == 2


def test_unregistered_layer_rejected(tmp_path):
    registry, log = _make_registry(tmp_path)
    protocol = PromotionProtocol(registry, log)
    result = _make_ablation_result("unknown", 0.20, "strong")
    with pytest.raises(ValueError):
        protocol.evaluate(result)
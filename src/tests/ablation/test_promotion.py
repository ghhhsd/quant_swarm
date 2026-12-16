"""
晋升/降级协议测试。
"""
import pytest

from qkernel.ablation.efficacy_budget import EfficacyBudget, MarketRegime
from qkernel.ablation.power_analysis import PowerResult
from qagents.ablation.comparator import AblationResult, BatchPnL
from qagents.ablation.layer_state import LayerStatus, TransitionAction, LayerStateRegistry
from qagents.ablation.promotion import PromotionProtocol
from qkernel.portfolio import PortfolioConfig
from qagents.ablation.promotion import compute_zombie_threshold
from qledger.event_log import SqliteEventLog


def _make_registry(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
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


def _make_budget(layer="test", mde=0.15):
    return EfficacyBudget(
        layer=layer, mde=mde,
        mde_derivation="从历史数据反推：成本后 Sharpe 通常比成本前低 30-50%",
        n_batches_min=4,
    )


def test_zombie_layer_archived(tmp_path):
    """僵尸层淘汰：累计批次超过阈值且效应 <= 0。"""
    registry, log = _make_registry(tmp_path)
    registry.register("zombie", LayerStatus.CANDIDATE)
    protocol = PromotionProtocol(registry, log)

    budget = _make_budget("zombie", mde=0.15)
    zombie_threshold = compute_zombie_threshold(budget)

    result = _make_ablation_result("zombie", effect=-0.01, strength="weak")
    decision = protocol.evaluate(
        result, budget=budget,
        cumulative_batches=zombie_threshold + 1,
    )
    assert decision.action == TransitionAction.DEMOTE
    assert "僵尸层" in decision.reason


def test_strong_evidence_promotes(tmp_path):
    """强证据 + 正增益 → 晋升。"""
    registry, log = _make_registry(tmp_path)
    registry.register("good", LayerStatus.CANDIDATE)
    protocol = PromotionProtocol(registry, log)
    budget = _make_budget("good")
    result = _make_ablation_result("good", effect=0.20, strength="strong")
    decision = protocol.evaluate(result, budget=budget, cumulative_batches=5)
    assert decision.action == TransitionAction.PROMOTE


def test_weak_evidence_kept(tmp_path):
    """弱证据 + 未到僵尸阈值 → 保持候选。"""
    registry, log = _make_registry(tmp_path)
    registry.register("weak", LayerStatus.CANDIDATE)
    protocol = PromotionProtocol(registry, log)
    budget = _make_budget("weak")
    result = _make_ablation_result("weak", effect=0.03, strength="weak")
    decision = protocol.evaluate(result, budget=budget, cumulative_batches=1)
    assert decision.action == TransitionAction.KEEP_CANDIDATE

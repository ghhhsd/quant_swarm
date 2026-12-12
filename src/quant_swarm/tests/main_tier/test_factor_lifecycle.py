"""因子生命周期 CANDIDATE → SHADOW → ACTIVE → RETIRED 测试。"""
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.memory.factor_memory import FactorState
from quant_swarm.main_tier.l6_skillstore.factor_lifecycle import FactorLifecycleManager


def _manager(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    return FactorLifecycleManager(event_log=log), log


def test_register_starts_candidate_and_writes_event(tmp_path):
    manager, log = _manager(tmp_path)
    manager.register("f1")
    assert manager.get_state("f1") == FactorState.CANDIDATE
    events = log.query("factor_state_transition")
    assert events
    assert events[-1].payload["to_state"] == "candidate"


def test_shadow_then_promote(tmp_path):
    manager, log = _manager(tmp_path)
    manager.register("f1")
    manager.start_shadow("f1", started_at="2026-01-01", threshold=0.3)
    assert manager.get_state("f1") == FactorState.SHADOW
    manager.promote("f1")
    assert manager.get_state("f1") == FactorState.ACTIVE
    states = [e.payload["to_state"] for e in log.query("factor_state_transition")]
    assert states == ["candidate", "shadow", "active"]


def test_retire_clears_weight(tmp_path):
    manager, log = _manager(tmp_path)
    manager.register("f1")
    manager.promote("f1")
    manager.retire("f1", reason="decay")
    assert manager.get_state("f1") == FactorState.RETIRED
    assert manager.get_weight_multiplier("f1") == 0.0
    assert "f1" in manager.get_retired_factors()

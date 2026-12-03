"""PromptGate 测试：覆盖新刀1a（串行化）和新刀6（数字回查）。"""
import pytest
from quant_swarm.main_tier.l7_agent_evolution.prompt_gate import PromptGate
from quant_swarm.main_tier.l7_agent_evolution.schema import PromptLearning, LearningAction


def make_learning(pid, skill, content="x" * 30,
                  just=("IC 下降 0.15，因为截面动量因子在样本外显著衰减，"
                        "且成交成本上升导致净收益进一步恶化"),
                  ref=None):
    return PromptLearning(
        proposal_id=pid, target_skill=skill, action=LearningAction.APPEND,
        content=content, justification=just, confidence=0.5,
        content_hash="h", batch_id="q1", proposed_at="now",
        referenced_facts=ref or {"ic_drop": 0.15},
    )


def test_schema_rejects_unverifiable_number(gate, performance_facts):
    """新刀6：数字无法回查 → Schema 失败。"""
    learning = make_learning("p1", "codegen", ref={"ic_drop": 0.99})
    decision = gate.apply(learning, performance_facts)
    assert not decision.applied
    assert "无法在 performance_facts 中核实" in decision.reason


def test_serialization_queues_second_learning(gate, performance_facts, log):
    """新刀1a：同 skill 第二条排队。"""
    l1 = make_learning("p1", "codegen")
    d1 = gate.apply(l1, performance_facts)
    assert d1.applied
    l2 = make_learning("p2", "codegen")
    d2 = gate.apply(l2, performance_facts)
    assert not d2.applied
    assert d2.serialization_status == "queued"
    assert d2.queue_position == 1
    assert len(log.query("prompt_learning_queued")) == 1


def test_finalize_marks_applied_verified(gate, performance_facts, log):
    """复核完成必须写 verified 事件，避免 skill 永久 busy。"""
    from quant_swarm.main_tier.l7_agent_evolution.skill_state_tracker import _is_pending

    decision = gate.apply(make_learning("p1", "codegen"), performance_facts)
    assert decision.applied
    applied = log.query("prompt_learning_applied")
    assert _is_pending(log, applied[0])

    gate.finalize("p1")
    assert log.query("prompt_learning_verified")
    assert not _is_pending(log, applied[0])


def test_finalize_due_writes_shadow_finalized(gate, performance_facts, log):
    """v5.4：待验证 shadow 可被事件驱动复核，并写 shadow_finalized。"""
    decision = gate.apply(make_learning("p_final", "codegen"),
                          performance_facts)
    assert decision.applied
    finalized = gate.finalize_due()
    assert len(finalized) == 1
    assert len(log.query("shadow_finalized")) == 1
    assert len(log.query("prompt_learning_verified")) == 1

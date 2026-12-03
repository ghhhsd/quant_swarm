"""SkillStateTracker 测试：覆盖新刀2（撤回不误删）和新刀3（降权触发）。"""
import pytest
from quant_swarm.main_tier.l7_agent_evolution.skill_state_tracker import SkillStateTracker


class FakeEvent:
    def __init__(self, payload): self.payload = payload


class FakeLog:
    def __init__(self): self.events = []
    def append(self, t, p): self.events.append((t, p))
    def query(self, t, filter=None, limit=None):
        out = [FakeEvent(p) for (et, p) in self.events if et == t]
        if filter:
            out = [e for e in out if all(e.payload.get(k) == v for k, v in filter.items())]
        return out[:limit] if limit else out


def test_retract_by_proposal_id_not_content_hash():
    """新刀2：同名 content 不误删。"""
    log = FakeLog()
    log.append("prompt_learning_applied", {
        "proposal_id": "q1:codegen:aaaa:0", "target_skill": "codegen",
        "content": "same content", "content_hash": "aaaa"})
    log.append("prompt_learning_applied", {
        "proposal_id": "q3:codegen:aaaa:0", "target_skill": "codegen",
        "content": "same content", "content_hash": "aaaa"})
    tracker = SkillStateTracker(log, skill_registry=None)
    tracker.rebuild()
    assert len(tracker.get_all_learnings("codegen")) == 2
    # 撤回 Q1
    log.append("prompt_learning_retracted", {
        "proposal_id": "q1:codegen:aaaa:0", "target_skill": "codegen",
        "content_hash": "aaaa"})
    tracker.rebuild()
    remaining = tracker.get_all_learnings("codegen")
    assert len(remaining) == 1
    assert remaining[0][0] == "q3:codegen:aaaa:0"


def test_downweight_triggers_on_nonsignificant():
    """新刀3：连续 2 次不显著 → 降权。"""
    log = FakeLog()
    log.append("prompt_learning_applied", {
        "proposal_id": "p1", "target_skill": "codegen",
        "content": "learn me", "content_hash": "h1"})
    log.append("prompt_learning_verification_result", {
        "proposal_id": "p1", "significant": False, "shift": 0.0})
    log.append("prompt_learning_verification_result", {
        "proposal_id": "p1", "significant": False, "shift": 0.0})
    tracker = SkillStateTracker(log, skill_registry=None)
    tracker.rebuild()
    assert tracker.get_all_learnings("codegen") != []
    assert tracker.get_active_learnings("codegen") == []
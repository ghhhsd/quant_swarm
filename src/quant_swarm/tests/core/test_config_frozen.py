"""配置冻结测试。"""
import pytest
from quant_swarm.core.config import (
    FrozenProjectCriteria, ProjectCriteria, DEFAULT_PROJECT_CRITERIA,
    INVARIANT_AGENT_PROMPTS_HARDCODED, INVARIANT_AGENT_PROMPTS_HASH,
    compute_invariant_agent_prompts_hash,
    assert_invariant_agent_prompts_unchanged,
)


def test_project_criteria_frozen():
    """ProjectCriteria frozen=True。"""
    c = ProjectCriteria("test", 90, "metric", 0.1, "archive")
    with pytest.raises(Exception):
        c.deadline_days = 180


def test_frozen_project_criteria():
    """FrozenProjectCriteria frozen=True。"""
    criteria = FrozenProjectCriteria(criteria={
        "test": ProjectCriteria("test", 90, "metric", 0.1, "archive"),
    })
    with pytest.raises(Exception):
        criteria.criteria = {}


def test_default_project_criteria():
    """默认判据完整。"""
    assert DEFAULT_PROJECT_CRITERIA.get("C5.5_economic") is not None
    assert DEFAULT_PROJECT_CRITERIA.get("L7_agent_evolution") is not None


def test_invariant_agent_prompts_hash():
    """不变 Agent prompt 哈希。"""
    h1 = compute_invariant_agent_prompts_hash()
    h2 = compute_invariant_agent_prompts_hash()
    assert h1 == h2
    assert h1 == INVARIANT_AGENT_PROMPTS_HASH


def test_assert_invariant_prompts_unchanged():
    """校验未篡改。"""
    assert_invariant_agent_prompts_unchanged(INVARIANT_AGENT_PROMPTS_HARDCODED)
    tampered = dict(INVARIANT_AGENT_PROMPTS_HARDCODED)
    tampered["risk_guard"] = "改过的 prompt"
    with pytest.raises(ValueError):
        assert_invariant_agent_prompts_unchanged(tampered)
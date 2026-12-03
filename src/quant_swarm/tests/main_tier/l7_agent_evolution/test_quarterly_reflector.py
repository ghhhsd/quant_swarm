"""QuarterlyReflector 测试：七步 CoT。"""
import pytest
from quant_swarm.main_tier.l7_agent_evolution.quarterly_reflector import (
    QuarterlyReflector, EVOLVABLE_SKILLS, INVARIANT_SKILLS,
)


def test_invariant_skills_not_in_evolvable():
    """invariant 层不可学。"""
    assert INVARIANT_SKILLS.isdisjoint(EVOLVABLE_SKILLS)


def test_max_proposals_is_three():
    """提案数上限 3。"""
    from quant_swarm.main_tier.l7_agent_evolution.quarterly_reflector import MAX_PROPOSALS
    assert MAX_PROPOSALS == 3
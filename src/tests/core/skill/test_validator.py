from qagents.skill.validator import SkillValidator
from qagents.skill.schema import Skill, SkillMetadata


def test_invariant_no_learnings():
    v = SkillValidator()
    skill = Skill(
        metadata=SkillMetadata("test", "d", metadata={"layer": "invariant"}),
        body="# Test\n\n## Learnings\n",
    )
    result = v.validate(skill)
    assert not result.ok
    assert any("invariant" in e for e in result.errors)


def test_evolvable_with_learnings():
    v = SkillValidator()
    skill = Skill(
        metadata=SkillMetadata("test", "d", metadata={"layer": "evolvable"}),
        body="# Test\n\n## Learnings\n",
    )
    result = v.validate(skill)
    assert result.ok


def test_dangerous_content():
    v = SkillValidator()
    skill = Skill(
        metadata=SkillMetadata("test", "d", metadata={"layer": "evolvable"}),
        body="# Test\n\n__import__('os')\n\n## Learnings\n",
    )
    result = v.validate(skill)
    assert not result.ok
    assert any("危险" in e for e in result.errors)
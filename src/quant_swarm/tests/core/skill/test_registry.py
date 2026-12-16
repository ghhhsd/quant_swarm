import pytest
from qagents.skill.registry import SkillRegistry
from qagents.skill.schema import Skill, SkillMetadata
from qledger.event_log import SqliteEventLog


def _make_skill(name="test"):
    m = SkillMetadata(name, "desc", metadata={"layer": "evolvable"})
    return Skill(metadata=m, body="# Test\n\n## Learnings\n")


def test_register(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    registry = SkillRegistry(event_log=log)
    reg = registry.register(_make_skill())
    assert reg.name == "test"
    assert registry.get("test") is not None


def test_inject_learnings(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    registry = SkillRegistry(event_log=log)
    registry.register(_make_skill())
    injected = registry.get_with_learnings("test", "new learning")
    assert "new learning" in injected.body
    assert "new learning" not in registry.get("test").body


def test_register_invalid_name(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    registry = SkillRegistry(event_log=log)
    with pytest.raises(Exception):
        registry.register(Skill(
            metadata=SkillMetadata("Invalid Name", "d"), body="body"))
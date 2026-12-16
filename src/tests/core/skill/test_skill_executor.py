"""Skill 执行器测试。

覆盖：
1. Skill 不存在被拒
2. required_tools 不存在被拒
3. 正常返回 system_prompt
4. 注入 learnings
"""
import pytest

from qagents.skill.executor import SkillExecutor
from qagents.skill.registry import SkillRegistry
from qagents.skill.schema import Skill, SkillMetadata
from qagents.tool.registry import ToolRegistry
from qagents.tool.contract import ToolContract, ToolPermission
from qledger.event_log import SqliteEventLog


def _make_env(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    skill_registry = SkillRegistry(log)
    tool_registry = ToolRegistry(log)
    return skill_registry, tool_registry, log


def _make_skill(name="codegen", required_tools="tool_a"):
    m = SkillMetadata(
        name, "desc",
        metadata={"layer": "evolvable", "required_tools": required_tools},
    )
    return Skill(metadata=m, body="# Test\n\n## Learnings\n")


def test_skill_not_found(tmp_path):
    """Skill 不存在被拒。"""
    skill_registry, tool_registry, _ = _make_env(tmp_path)
    executor = SkillExecutor(skill_registry, tool_registry)
    result = executor.execute("nonexistent")
    assert not result.ok
    assert "不存在" in result.error


def test_required_tool_missing(tmp_path):
    """required_tools 不存在被拒。"""
    skill_registry, tool_registry, _ = _make_env(tmp_path)
    skill_registry.register(_make_skill(required_tools="missing_tool"))
    executor = SkillExecutor(skill_registry, tool_registry)
    result = executor.execute("codegen")
    assert not result.ok
    assert "missing_tool" in result.error


def test_execute_success(tmp_path):
    """正常执行返回 system_prompt。"""
    skill_registry, tool_registry, _ = _make_env(tmp_path)
    # 先注册 Tool
    tool_registry.register(ToolContract(
        name="tool_a", description="d",
        input_schema={}, output_schema={},
        permission=ToolPermission.READ,
        handler=lambda: None,
    ))
    skill_registry.register(_make_skill())
    executor = SkillExecutor(skill_registry, tool_registry)
    result = executor.execute("codegen")
    assert result.ok
    assert "# Test" in result.system_prompt


def test_inject_learnings(tmp_path):
    """注入 learnings。"""
    skill_registry, tool_registry, _ = _make_env(tmp_path)
    tool_registry.register(ToolContract(
        name="tool_a", description="d",
        input_schema={}, output_schema={},
        permission=ToolPermission.READ,
        handler=lambda: None,
    ))
    skill_registry.register(_make_skill())
    executor = SkillExecutor(skill_registry, tool_registry)
    result = executor.execute("codegen", learnings="new learning")
    assert result.ok
    assert "new learning" in result.system_prompt
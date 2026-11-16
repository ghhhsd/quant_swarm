"""Skill 执行器（v5.1）。

职责：
1. 加载 Skill（Progressive Disclosure）
2. 校验 required_tools 存在
3. 构造 system prompt
4. 若有 scripts/，在沙箱中执行
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.skill.registry import SkillRegistry
from core.skill.schema import Skill
from core.tool.registry import ToolRegistry


@dataclass
class SkillExecutionResult:
    ok: bool
    skill_name: str
    system_prompt: str = ""
    tool_results: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None


class SkillExecutor:
    """Skill 执行器。"""

    def __init__(self, skill_registry: SkillRegistry,
                 tool_registry: ToolRegistry):
        self.skill_registry = skill_registry
        self.tool_registry = tool_registry

    def execute(self, skill_name: str,
                learnings: str = "") -> SkillExecutionResult:
        skill = self.skill_registry.get(skill_name)
        if skill is None:
            return SkillExecutionResult(
                ok=False, skill_name=skill_name,
                error=f"Skill {skill_name} 不存在")

        # 校验 required_tools
        for tool in skill.metadata.required_tools:
            if not self.tool_registry.exists(tool):
                return SkillExecutionResult(
                    ok=False, skill_name=skill_name,
                    error=f"Skill 依赖的 Tool 不存在: {tool}")

        # 注入 learnings
        if learnings:
            skill = skill.inject_learnings(learnings)

        return SkillExecutionResult(
            ok=True,
            skill_name=skill_name,
            system_prompt=skill.body,
        )
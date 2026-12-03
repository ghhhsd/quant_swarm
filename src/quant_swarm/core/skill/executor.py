"""Skill 执行器（v5.1）。

职责：
1. 加载 Skill（Progressive Disclosure）
2. 校验 required_tools 存在
3. 构造 system prompt
4. 若有 scripts/，在沙箱中执行

v5.3 扩展：
- execute() 加 include_shadow 参数（默认 False）。
- shadow 副本默认不进 system_prompt（P1-1：影子 Learnings 不进主干）。
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from quant_swarm.core.skill.registry import SkillRegistry
from quant_swarm.core.skill.schema import Skill
from quant_swarm.core.tool.registry import ToolRegistry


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
                learnings: str = "",
                include_shadow: bool = False) -> SkillExecutionResult:
        """执行 Skill。

        【v5.3】include_shadow=False（默认）：注入 learnings 后若变成 shadow 副本，
        则拒绝进 system_prompt（影子 Learnings 不进主干）。
        include_shadow=True：允许 shadow（仅调试/影子链路用）。
        """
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

        # 【v5.3】shadow 过滤
        if skill.is_shadow() and not include_shadow:
            return SkillExecutionResult(
                ok=False, skill_name=skill_name,
                error="shadow 副本默认不进主干 system_prompt（include_shadow=False）")

        return SkillExecutionResult(
            ok=True,
            skill_name=skill_name,
            system_prompt=skill.body,
        )

# TODO(v5.4): execute() 目前只做"required_tools 存在 + 构造 prompt"，
#   不是真正的 smoke test（不跑 scripts/）。
#   为什么：v5.1 的 SkillExecutor 没有 smoke_test，且 scripts/ 执行依赖沙箱。
#   预期阶段：v5.4
#   关联组件：core/skill/executor.py（需补 scripts/ 执行）
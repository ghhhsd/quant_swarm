"""
Skill 校验器（v4.3，对齐 Agent Skills 开放标准）。

校验项：
1. 标准字段（已在 schema 的 __post_init__ 里校验）
2. 目录名与 name 一致（标准要求）
3. required_tools 必须存在（若提供 ToolRegistry）
4. capabilities 与 AGENT_CAPABILITIES 一致（若提供）
5. invariant 层不能有 Learnings 占位符
6. 正文不能包含危险内容
"""
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from quant_swarm.core.skill.schema import Skill


@dataclass
class ValidationResult:
    """校验结果。"""
    ok: bool
    errors: List[str]
    warnings: List[str]


class SkillValidator:
    """
    Skill 校验器。

    用法：
        validator = SkillValidator(
            available_tools={"dsl_generation", "dedup_check"},
            agent_capabilities=AGENT_CAPABILITIES,
        )
        result = validator.validate(skill)
    """

    def __init__(self,
                 available_tools: Optional[List[str]] = None,
                 agent_capabilities: Optional[dict] = None):
        self.available_tools = set(available_tools or [])
        self.agent_capabilities = agent_capabilities or {}

    def validate(self, skill: Skill) -> ValidationResult:
        """校验 Skill。"""
        errors: List[str] = []
        warnings: List[str] = []

        # 1) 目录名与 name 一致（标准要求）
        if skill.skill_dir:
            dir_name = Path(skill.skill_dir).parent.name
            if dir_name and dir_name != skill.metadata.name:
                errors.append(
                    f"name ({skill.metadata.name}) 必须与父目录名 "
                    f"({dir_name}) 一致"
                )

        # 2) required_tools 必须存在
        if self.available_tools:
            for tool in skill.metadata.required_tools:
                if tool not in self.available_tools:
                    errors.append(f"required_tool 不存在: {tool}")

        # 3) capabilities 与 AGENT_CAPABILITIES 一致
        if self.agent_capabilities:
            expected = self.agent_capabilities.get(skill.metadata.name)
            if expected is not None:
                actual = set(skill.metadata.capabilities)
                if actual != expected:
                    errors.append(
                        f"capabilities 与 AGENT_CAPABILITIES 不一致: "
                        f"skill={actual}, expected={expected}"
                    )

        # 4) invariant 层不能有 Learnings 占位符
        has_learnings = "## Learnings" in skill.body
        if skill.metadata.layer == "invariant":
            if has_learnings:
                errors.append(
                    "invariant 层不能有 Learnings 占位符（不可被 L7 修改）")
        elif skill.metadata.layer == "evolvable":
            if not has_learnings:
                warnings.append(
                    "evolvable 层建议有 ## Learnings 占位符（供 L7 注入）")

        # 5) 正文不能包含危险内容
        forbidden_patterns = ["__import__", "eval(", "exec(", "open("]
        for pattern in forbidden_patterns:
            if pattern in skill.body:
                errors.append(f"正文包含危险内容: {pattern}")

        return ValidationResult(
            ok=len(errors) == 0,
            errors=errors,
            warnings=warnings,
        )
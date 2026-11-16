"""Skill 系统（v5.1，对齐 Agent Skills 开放标准）。

标准来源：https://agentskills.io/specification
"""
from core.skill.schema import Skill, SkillMetadata
from core.skill.parser import SkillParser, SkillParseError
from core.skill.validator import SkillValidator, ValidationResult
from core.skill.registry import SkillRegistry, SkillRegistration
from core.skill.loader import SkillLoader
from core.skill.executor import SkillExecutor, SkillExecutionResult

__all__ = [
    "Skill", "SkillMetadata",
    "SkillParser", "SkillParseError",
    "SkillValidator", "ValidationResult",
    "SkillRegistry", "SkillRegistration",
    "SkillLoader",
    "SkillExecutor", "SkillExecutionResult",
]
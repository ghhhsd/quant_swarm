"""Skill 系统（v5.1，对齐 Agent Skills 开放标准）。

标准来源：https://agentskills.io/specification
"""
from core.skill.schema import Skill, SkillMetadata
from core.skill.parser import SkillParser, SkillParseError
from core.skill.validator import SkillValidator, ValidationResult
from core.skill.registry import SkillRegistry, SkillRegistration
from core.skill.loader import SkillLoader
from core.skill.executor import SkillExecutor, SkillExecutionResult
# v5.7 E1：契约层解析 / 红线守卫 / 技能图
from core.skill.spec import (
    SkillSpec, EvalAnchor, LearningsPolicy, GoldenCase, SpecError,
    parse_spec, load_spec, parse_golden_cases, load_golden_cases,
    verify_contract_hash, assert_evolution_allowed,
)
from core.skill.contract_guard import (
    ContractGuard, ContractWriteRejected, CONTRACT_FILENAMES,
    HUMAN_ADR_ACTOR, check_staged_contract_paths,
)
from core.skill.graph import (
    SkillGraph, SkillGraphError, ToolLoadFailure,
    assert_no_implicit_skill_calls, check_skill_tools,
)
# v5.7 E2/E3：经验层治理与评估锚点
from core.skill.learnings_governance import (
    LearningScope, ScopeContext, ScopedLearning, ArchiveDecision, ConflictPair,
    VALID_SCOPES, normalize_scope, scope_allows, injectable_text,
    select_for_archive, detect_conflict,
)
from core.skill.baseline import (
    BaselineResult, compare_to_baseline, assert_no_regression,
)

__all__ = [
    "Skill", "SkillMetadata",
    "SkillParser", "SkillParseError",
    "SkillValidator", "ValidationResult",
    "SkillRegistry", "SkillRegistration",
    "SkillLoader",
    "SkillExecutor", "SkillExecutionResult",
    "SkillSpec", "EvalAnchor", "LearningsPolicy", "GoldenCase", "SpecError",
    "parse_spec", "load_spec", "parse_golden_cases", "load_golden_cases",
    "verify_contract_hash", "assert_evolution_allowed",
    "ContractGuard", "ContractWriteRejected", "CONTRACT_FILENAMES",
    "HUMAN_ADR_ACTOR", "check_staged_contract_paths",
    "SkillGraph", "SkillGraphError", "ToolLoadFailure",
    "assert_no_implicit_skill_calls", "check_skill_tools",
    "LearningScope", "ScopeContext", "ScopedLearning", "ArchiveDecision",
    "ConflictPair", "VALID_SCOPES", "normalize_scope", "scope_allows",
    "injectable_text", "select_for_archive", "detect_conflict",
    "BaselineResult", "compare_to_baseline", "assert_no_regression",
]
"""Skill 系统（v5.1，对齐 Agent Skills 开放标准）。

标准来源：https://agentskills.io/specification
"""
from quant_swarm.core.skill.schema import Skill, SkillMetadata
from quant_swarm.core.skill.parser import SkillParser, SkillParseError
from quant_swarm.core.skill.validator import SkillValidator, ValidationResult
from quant_swarm.core.skill.registry import SkillRegistry, SkillRegistration
from quant_swarm.core.skill.loader import SkillLoader
from quant_swarm.core.skill.executor import SkillExecutor, SkillExecutionResult
# v5.7 E1：契约层解析 / 红线守卫 / 技能图
from quant_swarm.core.skill.spec import (
    SkillSpec, EvalAnchor, LearningsPolicy, GoldenCase, SpecError,
    parse_spec, load_spec, parse_golden_cases, load_golden_cases,
    verify_contract_hash, assert_evolution_allowed,
)
from quant_swarm.core.skill.contract_guard import (
    ContractGuard, ContractWriteRejected, CONTRACT_FILENAMES,
    HUMAN_ADR_ACTOR, check_staged_contract_paths,
)
from quant_swarm.core.skill.graph import (
    SkillGraph, SkillGraphError, ToolLoadFailure,
    assert_no_implicit_skill_calls, check_skill_tools,
)
# v5.7 E2/E3：经验层治理与评估锚点
from quant_swarm.core.skill.learnings_governance import (
    LearningScope, ScopeContext, ScopedLearning, ArchiveDecision, ConflictPair,
    VALID_SCOPES, normalize_scope, scope_allows, injectable_text,
    select_for_archive, detect_conflict,
)
from quant_swarm.core.skill.baseline import (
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
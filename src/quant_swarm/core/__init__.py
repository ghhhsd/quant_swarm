"""
core 包入口。

只 re-export 最常用的接口。具体子模块通过显式 import 访问。
"""
from core.config import (
    INVARIANT_CORE, FrozenThresholds, KernelConfig,
    GLOBAL_THRESHOLDS, GLOBAL_KERNEL,
    FamilyDefinition, FamilyRegistry, GLOBAL_FAMILY_REGISTRY,
    FrozenProjectCriteria, ProjectCriteria, GLOBAL_PROJECT_CRITERIA,
    compute_invariant_agent_prompts_hash, INVARIANT_AGENT_PROMPTS_HASH,
    assert_invariant_agent_prompts_unchanged,
    ConfigVersion, ConfigVersionManager,
)
from core.event_log import Event, EventLog, GLOBAL_EVENT_LOG
from core.invariant import (
    InvariantRegistry, InvariantViolation,
    compute_hash, canonicalize, canonical_json,
    diff, DiffResult, InvariantVersion, create_version,
)
from core.threshold_commit import (
    ThresholdCommitter, ThresholdDerivation, CommittedThreshold,
    ThresholdViolation,
)

__all__ = [
    # config
    "INVARIANT_CORE", "FrozenThresholds", "KernelConfig",
    "GLOBAL_THRESHOLDS", "GLOBAL_KERNEL",
    "FamilyDefinition", "FamilyRegistry", "GLOBAL_FAMILY_REGISTRY",
    "FrozenProjectCriteria", "ProjectCriteria", "GLOBAL_PROJECT_CRITERIA",
    "compute_invariant_agent_prompts_hash", "INVARIANT_AGENT_PROMPTS_HASH",
    "assert_invariant_agent_prompts_unchanged",
    "ConfigVersion", "ConfigVersionManager",
    # event_log
    "Event", "EventLog", "GLOBAL_EVENT_LOG",
    # invariant
    "InvariantRegistry", "InvariantViolation",
    "compute_hash", "canonicalize", "canonical_json",
    "diff", "DiffResult", "InvariantVersion", "create_version",
    # threshold_commit
    "ThresholdCommitter", "ThresholdDerivation", "CommittedThreshold",
    "ThresholdViolation",
]
"""
core 包入口。

只 re-export 最常用的接口。具体子模块通过显式 import 访问。
"""
from quant_swarm.core.config import (
    INVARIANT_CORE, FrozenThresholds, KernelConfig,
    GLOBAL_THRESHOLDS, GLOBAL_KERNEL,
    FamilyDefinition, FamilyRegistry, GLOBAL_FAMILY_REGISTRY,
    FrozenProjectCriteria, ProjectCriteria, GLOBAL_PROJECT_CRITERIA,
    compute_invariant_agent_prompts_hash, INVARIANT_AGENT_PROMPTS_HASH,
    assert_invariant_agent_prompts_unchanged,
    ConfigVersion, ConfigVersionManager,
)
# Q12：JSONL EventLog 仅由 core.event_log 导出供旧备份读取，不在 core 顶层再导出
from quant_swarm.core.event_log import (
    Event, SqliteEventLog,
)
from quant_swarm.core.invariant import (
    InvariantRegistry, InvariantViolation,
    compute_hash, canonicalize, canonical_json,
    diff, DiffResult, InvariantVersion, create_version,
)
from quant_swarm.core.threshold_commit import (
    ThresholdCommitter, ThresholdDerivation, CommittedThreshold,
    ThresholdViolation,
)
from quant_swarm.core.judge_lineage import (
    JudgeLineage, JudgeScorePoint, judge_config_key,
    judge_segment_scores, assert_same_judge_segment,
    assert_judge_series_same_segment, audit_judge_change,
    CrossJudgeSegmentError, UnapprovedJudgeChangeError,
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
    "Event", "SqliteEventLog",
    # invariant
    "InvariantRegistry", "InvariantViolation",
    "compute_hash", "canonicalize", "canonical_json",
    "diff", "DiffResult", "InvariantVersion", "create_version",
    # threshold_commit
    "ThresholdCommitter", "ThresholdDerivation", "CommittedThreshold",
    "ThresholdViolation",
    # judge lineage (v6.9)
    "JudgeLineage", "JudgeScorePoint", "judge_config_key",
    "judge_segment_scores", "assert_same_judge_segment",
    "assert_judge_series_same_segment", "audit_judge_change",
    "CrossJudgeSegmentError", "UnapprovedJudgeChangeError",
]
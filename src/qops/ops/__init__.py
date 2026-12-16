"""运维门面（v2 §7 阶段 5：调度 / 成本 / trace 的统一入口）。

Q98：旧 `quant_swarm.core.ops` 包级 re-export 的符号全部在本包导出，
测试可直接 `from qops.ops import X`，不再经旧 shim 包。
"""
from qops.ops.run_context import (
    RunContext, RunSummary, close_context,
)
from qops.ops.run_lifecycle import (
    RunLifecycleError, RunPhase, STAGES_ORDERED, PRODUCTION_STAGES,
    FULL_RUN_STAGES, RecoveredRun, RunCheckpoint, RunRecovery,
)
from qops.ops.cost_benefit_feedback import (
    FeedbackAction, FeedbackThresholds, FeedbackDecision, decide,
    CostBenefitFeedback,
)

__all__ = [
    "RunContext", "RunSummary", "close_context",
    "RunLifecycleError", "RunPhase", "STAGES_ORDERED", "PRODUCTION_STAGES",
    "FULL_RUN_STAGES", "RecoveredRun", "RunCheckpoint", "RunRecovery",
    "FeedbackAction", "FeedbackThresholds", "FeedbackDecision", "decide",
    "CostBenefitFeedback",
]

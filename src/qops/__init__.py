"""qops：运维门面（G5 目标拓扑，Q89）。

职责：run 身份、模式门控、运行生命周期、成本→收益反馈、成本/trace 门面。
按设计稿 §3.2，依赖方向位于 qorchestrator 之后（组合根回收到包内）；
当前 strangler 过渡态下对 core.llm.cost_tracker / core.observability.tracer
这两处横切基础设施保留向下依赖（它们不属任何 q* 层，且被 LLM/网络层共享）。
"""
from qops.runmode import (
    RunMode, RuntimeMode, ModeViolationError,
    assert_mode_consistent, enter_mode,
    assert_execution_countable, execution_trial_mode,
    assert_same_execution_world,
)
from qops.run_identity import RunIdentity
from qops.research_mode import (
    TRIAL_MODE_FORMAL, TRIAL_MODE_EXPLORATORY,
    trial_mode_for, assert_formal, enter_research_mode,
)
from qops.ops import RunContext, RunSummary, close_context
from qops.ops.run_lifecycle import (
    RunLifecycleError, RunPhase, STAGES_ORDERED,
    PRODUCTION_STAGES, FULL_RUN_STAGES, RecoveredRun,
    RunCheckpoint, RunRecovery,
)
from qops.ops.cost_benefit_feedback import (
    FeedbackAction, FeedbackThresholds, FeedbackDecision,
    decide, CostBenefitFeedback,
)

__all__ = [
    "RunMode", "RuntimeMode", "ModeViolationError",
    "assert_mode_consistent", "enter_mode",
    "assert_execution_countable", "execution_trial_mode",
    "assert_same_execution_world",
    "RunIdentity",
    "TRIAL_MODE_FORMAL", "TRIAL_MODE_EXPLORATORY",
    "trial_mode_for", "assert_formal", "enter_research_mode",
    "RunContext", "RunSummary", "close_context",
    "RunLifecycleError", "RunPhase", "STAGES_ORDERED",
    "PRODUCTION_STAGES", "FULL_RUN_STAGES", "RecoveredRun",
    "RunCheckpoint", "RunRecovery",
    "FeedbackAction", "FeedbackThresholds", "FeedbackDecision",
    "decide", "CostBenefitFeedback",
]

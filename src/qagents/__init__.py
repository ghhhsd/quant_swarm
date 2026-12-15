"""qagents：研究角色包（G3 目标拓扑，Q89/Q90）。

职责：L0 配额治理 / L1 叙事与因子门 / L2 编码与辩论 / L7 反思与沉淀。
依赖：qledger（事实源）+ qkernel（failure/dsl）+ qops（runmode）+ 横切 qs_other。

**纯惰性聚合**：顶层不 import 任何子模块。Q90 G3 实测——急切反射子包
（l1_favor → core.research → ablation → l5_vag → l1_favor shim）构成
import 时循环（有据，子进程失败）。__getattr__ 按需在子包中查找符号。
"""
import importlib as _ql_imp

_SUBMODULES = ("qagents.l0_governance", "qagents.l1_favor",
               "qagents.l2_agents", "qagents.l7_agent_evolution")

# 静态符号表（不 import 子模块，避免 import 时循环；__getattr__ 按需解析）
__all__ = [
    "GovernanceLayer",
    "BudgetExceeded",
    "RoundQuota",
    "L0ThresholdLifecycle",
    "SearchSideAdjustment",
    "NarrativeGate",
    "NarrativeGateResult",
    "Narrative",
    "NarrativeCommitment",
    "NarrativeCommitter",
    "Direction",
    "DecayPattern",
    "Narrator",
    "NarrationResult",
    "FailureType",
    "FailureTrace",
    "HEAL_STRATEGY",
    "RETRYABLE",
    "NarrativeConsistencyChecker",
    "ConsistencyResult",
    "FactChecker",
    "FactCheckResult",
    "AuditedLLMClient",
    "create_llm_client",
    "LLMClient",
    "StubLLMClient",
    "OpenAIClient",
    "LLMCallRecord",
    "BaseAgent",
    "AgentFailure",
    "AnalystAgent",
    "AnalystReport",
    "DebateAgent",
    "DebateSession",
    "DebateSummary",
    "CodegenAgent",
    "CodegenReport",
    "MultiAgentNetwork",
    "NetworkResult",
    "NightlyGrade",
    "PromptLearning",
    "GateDecision",
    "VerificationDecision",
    "SkillLayer",
    "LearningAction",
    "SerializationStatus",
    "SecondLayerStatus",
    "GRADING_PARAMS",
    "VERIFICATION_PARAMS",
    "GradingParams",
    "VerificationParams",
    "GradingThresholdManager",
    "SkillStateTracker",
    "NightlyGrader",
    "compute_skill_score",
    "adjust_sharpe",
    "QuarterlyReflector",
    "ReflectionResult",
    "PromptGate",
    "SerializationManager",
    "within_skill_intercept_shift",
    "InterceptShiftResult",
    "MdeProvider",
]


def __getattr__(name):
    if name.startswith("_"):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    for mod in _SUBMODULES:
        m = _ql_imp.import_module(mod)
        if name in (getattr(m, "__all__", None) or ()) or hasattr(m, name):
            value = getattr(m, name)
            globals()[name] = value
            return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

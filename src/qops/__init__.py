"""qops：运维门面（G5 目标拓扑，Q89）。

职责：run 身份、模式门控、运行生命周期、成本→收益反馈、成本/trace 门面。
按设计稿 §3.2，依赖方向位于 qorchestrator 之后；当前 strangler 过渡态下对
core.llm.cost_tracker / core.observability.tracer 这两处横切基础设施保留向下
依赖（它们不属任何 q* 层，且被 LLM/网络层共享）。

**纯惰性聚合**：顶层不 import 任何子模块。Q90 G2 收尾批实测——急切 import
qops.ops 会在「qkernel.l4_sandbox → core.runmode shim → qops.runmode」冷启动
顺序下拉起 `qops.ops.run_context → core.llm.cost_tracker → core.llm.__init__
→ core.runmode shim（部分初始化）` 的 import 时循环。__getattr__ 按需解析，
子模块直接 import 的路径不受影响，符号同一性不变。
"""
import importlib as _ql_imp

_SUBMODULES = (
    "qops.runmode",
    "qops.run_identity",
    "qops.research_mode",
    "qops.ops",
    "qops.ops.run_lifecycle",
    "qops.ops.cost_benefit_feedback",
)
# 旧路径 shim 用 `from qops import runmode as _ql_src` 取子模块本身；惰性聚合
# 必须能解析子模块名，否则 __getattr__ 会继续遍历到 qops.ops 触发 import 环。
_SUBMOD_NAMES = {"runmode", "run_identity", "research_mode", "ops"}

# 静态符号表（不 import 子模块，避免 import 时循环；__getattr__ 按需解析）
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


def __getattr__(name):
    if name.startswith("_"):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if name in _SUBMOD_NAMES:
        value = _ql_imp.import_module(f"qops.{name}")
        globals()[name] = value
        return value
    for mod in _SUBMODULES:
        m = _ql_imp.import_module(mod)
        if name in (getattr(m, "__all__", None) or ()) or hasattr(m, name):
            value = getattr(m, name)
            globals()[name] = value  # 缓存，避免重复查找
            return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    names = set(globals())
    for mod in _SUBMODULES:
        m = _ql_imp.import_module(mod)
        names.update(getattr(m, "__all__", None) or ())
    return sorted(names)

"""qkernel：研究计算包（G2 目标拓扑，Q89/Q90）。

职责：DSL→AST→沙箱、因子求值、组合与成本（设计稿 §3.2）。
strangler 落地（Q90）：cost/backtest/portfolio/dsl/executor/failure 全部迁入，
新包为真相源，旧路径（core.* / main_tier.l1_favor.failure）留薄 shim。

依赖方向：qdata/qpanel/qstats → qledger → qkernel，不得 import 上层 q* 包。
过渡态保留对 `core.features`（特征工程横切辅助，被 core.config 共享）的向下
依赖，不属任何 q* 层。

**纯惰性聚合**：顶层不 import 任何子模块。Q90 G3 实测——急切 import 子模块
（dsl → ... → qagents.l7 → core.research → ablation → l5_vag → l1_favor shim
→ 正在初始化的 qagents.l1_favor）构成 import 时循环（有据，子进程失败）。
__getattr__ 按需在子包中查找符号，把加载推迟到首次访问；调用方通常直接从
子模块 import，不受影响。
"""
import importlib as _ql_imp

_SUBMODULES = (
    "qkernel.cost", "qkernel.backtest", "qkernel.portfolio",
    "qkernel.dsl", "qkernel.executor", "qkernel.failure",
    "qkernel.l4_sandbox",
)

# 静态符号表（不 import 子模块，避免 import 时循环；__getattr__ 按需解析）
__all__ = [
    "CostScenario",
    "CostScenarioName",
    "get_scenario",
    "all_scenarios",
    "DEFAULT_SCENARIOS",
    "CostModel",
    "CostBreakdown",
    "apply_costs",
    "SensitivityAnalyzer",
    "SensitivityReport",
    "ScenarioSharpe",
    "CapacityCurve",
    "CapacityEstimator",
    "CapacityReport",
    "CapacityTier",
    "TIER_BOUNDARIES",
    "TIER_MONITOR_FREQUENCY_DAYS",
    "HonestyAnalyzer",
    "ResidualOptimismReport",
    "Panel",
    "PanelData",
    "FactorEvaluator",
    "PositionBuilder",
    "FactorBacktestResult",
    "BatchBacktestResult",
    "BatchBacktester",
    "OOSBatch",
    "generate_oos_batches",
    "build_tradable_mask",
    "ensure_tradable_mask",
    "apply_mask_to_positions",
    "industry_neutralize",
    "industry_neutralize_batch",
    "PortfolioConfig",
    "WeightingScheme",
    "WeightingSchemeImpl",
    "compute_weights",
    "TurnoverBreakdown",
    "compute_turnover",
    "PortfolioResult",
    "BatchPortfolioSummary",
    "PortfolioBuilder",
    "BatchPortfolioBuilder",
    "FunctionSignature",
    "FUNCTION_SIGNATURES",
    "ALLOWED_FUNCS",
    "ALLOWED_NODES",
    "BINOP_TYPE_RULES",
    "COMPARE_TYPE_RULES",
    "ASTCheckResult",
    "SemanticCheckResult",
    "ContractCheckResult",
    "DSLCheckResult",
    "check_ast",
    "SemanticChecker",
    "SemanticConfig",
    "TypeInference",
    "TypeInferenceResult",
    "ContractChecker",
    "DSLChecker",
    "ALLOWED_FIELDS",
    "semantic_check",
    "ExecutorResult",
    "RestrictedEnv",
    "SubprocessExecutor",
    "DockerExecutor",
    "SandboxUnavailableError",
    "Executor",
    "ExecutorMode",
    "EngineBackend",
    "EngineConfig",
    "SandboxRuntime",
    "RuntimeConfig",
    "TestCase",
    "AST_ATTACK_CASES",
    "SEMANTIC_DANGER_CASES",
    "RESOURCE_ABUSE_CASES",
    "LEGIT_CASES",
    "all_test_cases",
    "ExecutorSecurityMetrics",
    "compute_metrics",
    "FailureType",
    "HEAL_STRATEGY",
    "RETRYABLE",
    "FailureTrace",
    "SandboxLayer",
    "CheckResult",
]


def __getattr__(name):
    if name.startswith("_"):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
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

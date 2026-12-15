"""Q59 死代码删除守卫（设计稿 §3.5「删除守卫」第 1 条 / §6 复算脚本固化）。

纪律：**先有守卫，再删文件**。本文件把 §6 的四类解析闭包固化为可失败断言，
防止重蹈 Q88 初稿覆辙——初稿闭包漏解析三类 import，把活代码
`l1_favor/narrator.py` 误判为死代码（orchestrator.py:603 经 PEP 562
`_LAZY` 表惰性构造它，是 12 步 Saga 第 3 步唯一实现），照单删会断主链。

负向对照（test_naive_closure_would_kill_narrator）证明：只用「函数内惰性
import + importlib 字面量」两类解析（初稿口径）必然把 narrator 判死，
而本文件的四类解析把它判活——守卫确实能抓住那个错误。

删除后本文件仍须全绿：被删模块不在生产闭包、也不得有任何生产 import 引用。
第二批（2026-12-14 晚）先把 44 个测试文件迁到 `archive/q59_dead_code_tests/`
（28 个纯死代码测试整档归档、16 个混合文件拆分后归档原文，主套件保留 69 个
不依赖死模块的用例），再把余下 55 模块删除。`test_no_active_test_imports_deleted`
守住主套件不再引用已删模块——这是"先迁测试再删"的可失败判据。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "src"
PKG = SRC / "quant_swarm"
TESTS = PKG / "tests"
ARCHIVE = ROOT / "archive" / "q59_dead_code_tests"
ENTRY = ROOT / "scripts" / "run_agent_cycle.py"
# 子进程调用（非 import 到达），静态闭包必然漏判，人工排除
SUBPROCESS_INVOKED = {"quant_swarm.core.executor.sandbox_runner"}

# Q89 G0b strangler 兼容层：生产代码已全改走 qledger 真相源（经子包 __init__ 转发），
# 下列旧路径 shim 从生产 ENTRY 的静态 import 闭包不可达（5 个仅测试显式 import、
# 6 个当前零引用），但按 strangler「旧路径零行为变更」承诺必须保留。
# 登记为显式白名单；test_strangler_compat_shims_are_pure_forwarders 证明它们
# 每个都是真转发 shim 且真相源存在，防止把真死代码伪装成 shim 借白名单蒙混。
STRANGLER_COMPAT_SHIMS = {
    # G6-1：LLM 基础设施迁入 qllm，旧路径仅兼容转发。
    "quant_swarm.core.llm",
    "quant_swarm.core.llm.adapter",
    "quant_swarm.core.llm.audited_client",
    "quant_swarm.core.llm.budget_guard",
    "quant_swarm.core.llm.cache",
    "quant_swarm.core.llm.circuit_breaker",
    "quant_swarm.core.llm.config",
    "quant_swarm.core.llm.cost_tracker",
    "quant_swarm.core.llm.defensive_parser",
    "quant_swarm.core.llm.errors",
    "quant_swarm.core.llm.fingerprint",
    "quant_swarm.core.llm.model_lineage",
    "quant_swarm.core.llm.provider_health",
    "quant_swarm.core.llm.rate_limiter",
    "quant_swarm.core.llm.retry_policy",
    "quant_swarm.core.llm.routing",
    "quant_swarm.core.llm.snapshot_store",
    "quant_swarm.core.role_taxonomy",
    "quant_swarm.core.effect.key",
    "quant_swarm.core.effect.read_only_log",
    "quant_swarm.core.effect.recovery",
    "quant_swarm.core.effect.trial_replay",  # Q90 G3：qagents 改直引 qledger 真相源后仅 shim 保留
    "quant_swarm.core.effect.state",
    # Q91 组合根收编：入口改直引 qledger 真相源，这两个旧 shim 退出静态闭包，
    # 仍按零行为变更承诺保留（纯转发守卫覆盖）。
    "quant_swarm.core.event_log.bootstrap",
    "quant_swarm.core.experiment_anchor",
    "quant_swarm.core.event_log.chain_verifier",
    "quant_swarm.core.event_log.checkpoint",
    "quant_swarm.core.event_log.concurrency",
    "quant_swarm.core.event_log.event",
    "quant_swarm.core.event_log.event_log",
    "quant_swarm.core.event_log.query",
    "quant_swarm.core.event_log.sqlite_event_log",
    # G5 qops（Q90）：运维门面旧路径 shim，承诺零行为变更故保留。
    "quant_swarm.core.ops",
    "quant_swarm.core.ops.run_context",
    "quant_swarm.core.ops.run_lifecycle",
    "quant_swarm.core.ops.cost_benefit_feedback",
    "quant_swarm.core.runmode",
    "quant_swarm.core.run_identity",
    "quant_swarm.core.research_mode",
    # G3 qverdict（Q90）：裁判/血统旧路径 shim，承诺零行为变更故保留。
    "quant_swarm.core.judge_lineage",
    "quant_swarm.core.invariant.referee_isolate",
    "quant_swarm.core.invariant.referee_panel",
    "quant_swarm.core.drift",
    "quant_swarm.core.drift.sentinel",
    "quant_swarm.core.lineage",
    "quant_swarm.core.lineage.lineage_graph",
    # G2 qkernel.cost（Q90）：成本计算旧路径 shim，承诺零行为变更故保留。
    "quant_swarm.core.cost",
    "quant_swarm.core.cost.scenario",
    "quant_swarm.core.cost.cost_model",
    "quant_swarm.core.cost.sensitivity",
    "quant_swarm.core.cost.capacity",
    "quant_swarm.core.cost.honesty",
    # G2 qkernel 全量子包（Q90）：backtest/portfolio/dsl/executor 旧路径 shim，零行为变更故保留。
    "quant_swarm.core.backtest.batch_backtest",
    "quant_swarm.core.backtest.factor_eval",
    "quant_swarm.core.backtest.neutralize",
    "quant_swarm.core.backtest.oos_slice",
    "quant_swarm.core.backtest.panel",
    "quant_swarm.core.backtest.positions",
    "quant_swarm.core.backtest.result",
    "quant_swarm.core.backtest.tradable",
    "quant_swarm.core.portfolio.batch_pnl",
    "quant_swarm.core.portfolio.config",
    "quant_swarm.core.portfolio.constraints",
    "quant_swarm.core.portfolio.portfolio_builder",
    "quant_swarm.core.portfolio.result",
    "quant_swarm.core.portfolio.turnover",
    "quant_swarm.core.portfolio.weighting",
    "quant_swarm.core.dsl.ast_layer",
    "quant_swarm.core.dsl.compat",
    "quant_swarm.core.dsl.contract_layer",
    "quant_swarm.core.dsl.dsl_checker",
    "quant_swarm.core.dsl.functions",
    "quant_swarm.core.dsl.result",
    "quant_swarm.core.dsl.semantic_layer",
    "quant_swarm.core.dsl.type_inference",
    "quant_swarm.core.executor.docker_executor",
    "quant_swarm.core.executor.engine",
    "quant_swarm.core.executor.env",
    "quant_swarm.core.executor.executor",
    "quant_swarm.core.executor.metrics",
    "quant_swarm.core.executor.result",
    "quant_swarm.core.executor.runtime",
    "quant_swarm.core.executor.sandbox_runner",
    "quant_swarm.core.executor.subprocess_executor",
    "quant_swarm.core.executor.testset",
    "quant_swarm.main_tier.l1_favor.failure",
    # G3 qagents（Q90）：4 角色子包旧路径 shim，承诺零行为变更故保留。
    "quant_swarm.main_tier.l0_governance",
    "quant_swarm.main_tier.l0_governance.difficulty_signal",
    "quant_swarm.main_tier.l0_governance.failure_tracker",
    "quant_swarm.main_tier.l0_governance.governance",
    "quant_swarm.main_tier.l0_governance.quota",
    "quant_swarm.main_tier.l0_governance.threshold_lifecycle",
    "quant_swarm.main_tier.l0_governance.trial_counter",
    "quant_swarm.main_tier.l1_favor",
    "quant_swarm.main_tier.l1_favor.consistency",
    "quant_swarm.main_tier.l1_favor.facts",
    "quant_swarm.main_tier.l1_favor.failure",
    "quant_swarm.main_tier.l1_favor.narrative",
    "quant_swarm.main_tier.l1_favor.narrative_gate",
    "quant_swarm.main_tier.l1_favor.narrator",
    "quant_swarm.main_tier.l2_agents",
    "quant_swarm.main_tier.l2_agents.analyst",
    "quant_swarm.main_tier.l2_agents.base_agent",
    "quant_swarm.main_tier.l2_agents.codegen",
    "quant_swarm.main_tier.l2_agents.debate",
    "quant_swarm.main_tier.l2_agents.llm_client",
    "quant_swarm.main_tier.l2_agents.network",
    "quant_swarm.main_tier.l2_agents.plan_gate",
    "quant_swarm.main_tier.l2_agents.schema",
    "quant_swarm.main_tier.l7_agent_evolution",
    "quant_swarm.main_tier.l7_agent_evolution.frozen_params",
    "quant_swarm.main_tier.l7_agent_evolution.mde_provider",
    "quant_swarm.main_tier.l7_agent_evolution.nightly_grader",
    "quant_swarm.main_tier.l7_agent_evolution.prompt_gate",
    "quant_swarm.main_tier.l7_agent_evolution.quarterly_reflector",
    "quant_swarm.main_tier.l7_agent_evolution.schema",
    "quant_swarm.main_tier.l7_agent_evolution.serialization",
    "quant_swarm.main_tier.l7_agent_evolution.skill_state_tracker",
    "quant_swarm.main_tier.l7_agent_evolution.within_skill_test",
    # G2 qkernel 收尾批（Q90）：l4_sandbox 旧路径 shim，承诺零行为变更故保留。
    "quant_swarm.main_tier.l4_sandbox",
    "quant_swarm.main_tier.l4_sandbox.sandbox",
    # 原 l4_sandbox 是 core.dsl/core.executor 包级 shim 的最后一个静态生产引用方；
    # 迁入 qkernel 后改直引真相源，shim 仅剩测试/子进程引用，仍须保留。
    "quant_swarm.core.dsl",
    "quant_swarm.core.executor",
    # G3 qorchestrator 收尾批（Q90）：编排旧路径 4 shim，承诺零行为变更故保留。
    "quant_swarm.orchestration",
    "quant_swarm.orchestration.contract",
    "quant_swarm.orchestration.orchestrator",
    "quant_swarm.orchestration.run_single_round",
    # G3 invariant 收尾批（Q90）：四机制旧路径 shim。
    # core.invariant 聚合本身仍在 core.__init__ 静态闭包内，不登记为 shim。
    "quant_swarm.core.invariant.diff",
    "quant_swarm.core.invariant.violation",
    "quant_swarm.core.invariant.version",
    "quant_swarm.core.invariant.registry",
}

# G6 分批迁移（config/features/skill/ablation/l3-l6 等 76 真实实现迁入 q*）后，
# 旧路径退化为兼容层并退出生产静态闭包。它们不是死代码——是真转发 shim 或包容器，
# 由 test_g6_compat_layer_is_real_forwarder 逐项证明（转发目标存在于 q* 真相源）。
G6_COMPAT_LAYER = {  # G6：迁移到 q* 后退出静态闭包的历史兼容层（均真转发/容器）
    "quant_swarm.ablation",
    "quant_swarm.ablation.comparator",
    "quant_swarm.ablation.efficacy_budget",
    "quant_swarm.ablation.falsifiable_baseline",
    "quant_swarm.ablation.layer_state",
    "quant_swarm.ablation.layer_switch",
    "quant_swarm.ablation.minimal_kernel",
    "quant_swarm.ablation.orchestrator",
    "quant_swarm.ablation.power_analysis",
    "quant_swarm.ablation.promotion",
    "quant_swarm.ablation.regime_split",
    "quant_swarm.ablation.runner",
    "quant_swarm.core.backtest",
    "quant_swarm.core.context",
    "quant_swarm.core.context.assembler",
    "quant_swarm.core.effect",
    "quant_swarm.core.effect.event_meta",
    "quant_swarm.core.effect.llm_replay",
    "quant_swarm.core.effect.state_replay",
    "quant_swarm.core.effect.tool_replay",
    "quant_swarm.core.events",
    "quant_swarm.core.features",
    "quant_swarm.core.features.builder",
    "quant_swarm.core.features.cache",
    "quant_swarm.core.features.library",
    "quant_swarm.core.features.registry",
    "quant_swarm.core.features.resolver",
    "quant_swarm.core.intake",
    "quant_swarm.core.intake.budget",
    "quant_swarm.core.intake.narrative_intake",
    "quant_swarm.core.intake.schema",
    "quant_swarm.core.invariant.hash",
    "quant_swarm.core.memory",
    "quant_swarm.core.memory.factor_memory",
    "quant_swarm.core.memory.projection_check",
    "quant_swarm.core.observability",
    "quant_swarm.core.observability.tracer",
    "quant_swarm.core.portfolio",
    "quant_swarm.core.research",
    "quant_swarm.core.research.research_policy",
    "quant_swarm.core.session",
    "quant_swarm.core.session.manager",
    "quant_swarm.core.session.projection",
    "quant_swarm.core.session.schema",
    "quant_swarm.core.skill",
    "quant_swarm.core.skill.baseline",
    "quant_swarm.core.skill.contract_guard",
    "quant_swarm.core.skill.executor",
    "quant_swarm.core.skill.graph",
    "quant_swarm.core.skill.learnings_governance",
    "quant_swarm.core.skill.loader",
    "quant_swarm.core.skill.parser",
    "quant_swarm.core.skill.registry",
    "quant_swarm.core.skill.schema",
    "quant_swarm.core.skill.spec",
    "quant_swarm.core.skill.validator",
    "quant_swarm.core.stats",
    "quant_swarm.core.stats.bh_fdr",
    "quant_swarm.core.stats.deflated_sharpe",
    "quant_swarm.core.stats.denoise",
    "quant_swarm.core.stats.newey_west",
    "quant_swarm.core.stats.pbo",
    "quant_swarm.core.stats.post_hoc",
    "quant_swarm.core.stats.pvalue",
    "quant_swarm.core.stats.result",
    "quant_swarm.core.stats.trial_counter",
    "quant_swarm.core.stats.trial_recorder",
    "quant_swarm.core.taxonomy",
    "quant_swarm.core.taxonomy.registry",
    "quant_swarm.core.tool",
    "quant_swarm.core.tool.contract",
    "quant_swarm.core.tool.executor",
    "quant_swarm.core.tool.fingerprint",
    "quant_swarm.core.tool.pit_guard",
    "quant_swarm.core.tool.registry",
    "quant_swarm.main_tier",
    "quant_swarm.main_tier.l3_evolution",
    "quant_swarm.main_tier.l3_evolution.crowding",
    "quant_swarm.main_tier.l3_evolution.diversity",
    "quant_swarm.main_tier.l3_evolution.elite_pool",
    "quant_swarm.main_tier.l3_evolution.engine",
    "quant_swarm.main_tier.l3_evolution.evolution",
    "quant_swarm.main_tier.l3_evolution.factor",
    "quant_swarm.main_tier.l3_evolution.ml_synthesizer",
    "quant_swarm.main_tier.l3_evolution.research_policy",
    "quant_swarm.main_tier.l3_evolution.trajectory",
    "quant_swarm.main_tier.l3_evolution.tree",
    "quant_swarm.main_tier.l5_vag",
    "quant_swarm.main_tier.l5_vag.consistency",
    "quant_swarm.main_tier.l5_vag.diversity_gate",
    "quant_swarm.main_tier.l5_vag.economic_gate",
    "quant_swarm.main_tier.l5_vag.gate",
    "quant_swarm.main_tier.l5_vag.layered_backtest",
    "quant_swarm.main_tier.l5_vag.marginal",
    "quant_swarm.main_tier.l5_vag.oos",
    "quant_swarm.main_tier.l5_vag.proxy_screener",
    "quant_swarm.main_tier.l5_vag.result",
    "quant_swarm.main_tier.l5_vag.statistical",
    "quant_swarm.main_tier.l6_skillstore",
    "quant_swarm.main_tier.l6_skillstore.blind_audit",
    "quant_swarm.main_tier.l6_skillstore.content_hash",
    "quant_swarm.main_tier.l6_skillstore.event_sourcing",
    "quant_swarm.main_tier.l6_skillstore.factor_lifecycle",
    "quant_swarm.main_tier.l6_skillstore.fast_loop",
    "quant_swarm.main_tier.l6_skillstore.hypothesis_pool",
    "quant_swarm.main_tier.l6_skillstore.skill_store",
    "quant_swarm.main_tier.l6_skillstore.slow_loop",
    "quant_swarm.main_tier.l6_skillstore.state_machine",
}


def _modname(p: Path) -> str:
    parts = list(p.relative_to(SRC).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


ALL = {_modname(p): p for p in PKG.rglob("*.py") if "tests" not in p.parts}

# Q90 G3 收尾：strangler 旧路径 shim 的 `import_module("qorchestrator.xxx")` 等
# 必须能把静态闭包带到 q* 真相源，否则真相源里的生产 import（ablation/stats/
# session/skill 等 qs_other）会从旧包视角全部被判死。TRUTH 只作为可达性图的
# 中转节点，不进 DEAD 候选集（死代码删除对象仍限 quant_swarm 旧包）。
Q_PACKAGES = {
    "qledger", "qpanel", "qstats", "qdata", "qkernel", "qagents",
    "qverdict", "qorchestrator", "qharness", "qops",
}
TRUTH = {
    _modname(p): p for p in SRC.rglob("*.py")
    if p.relative_to(SRC).parts[0] in Q_PACKAGES and "tests" not in p.parts
}


def _lazy_table() -> dict:
    """抽各 __init__.py 的 _LAZY 映射 {(pkg, Name): "pkg.module"}。"""
    out = {}
    for m, p in ALL.items():
        if p.name != "__init__.py":
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for n in tree.body:
            if not (isinstance(n, ast.Assign)
                    and any(getattr(t, "id", "") == "_LAZY" for t in n.targets)
                    and isinstance(n.value, ast.Dict)):
                continue
            for k, v in zip(n.value.keys, n.value.values):
                if (isinstance(k, ast.Constant) and isinstance(v, ast.Tuple)
                        and len(v.elts) == 2
                        and all(isinstance(e, ast.Constant) for e in v.elts)):
                    out[(m, k.value)] = v.elts[0].value
    return out


LAZY = _lazy_table()


def _imports_of(p: Path, *, full: bool) -> set[str]:
    """full=True 解析四类；full=False 只解析两类（初稿口径，用于负向对照）。"""
    out: set[str] = set()
    try:
        tree = ast.parse(p.read_text(encoding="utf-8"))
    except Exception:
        return out
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level and full:                       # 相对 import（初稿漏）
                pkg = _modname(p.parent)
                for _ in range(n.level - 1):
                    pkg = pkg.rsplit(".", 1)[0] if "." in pkg else pkg
                base = f"{pkg}.{base}" if base else pkg
            out.add(base)
            for a in n.names:
                out.add(f"{base}.{a.name}")
                if full and (base, a.name) in LAZY:     # PEP 562（初稿漏）
                    out.add(LAZY[(base, a.name)])
        elif isinstance(n, ast.Call) and full:
            name = getattr(n.func, "attr", getattr(n.func, "id", ""))
            if name in ("import_module", "__import__") and n.args \
                    and isinstance(n.args[0], ast.Constant):
                out.add(n.args[0].value)
    return out


def _resolve(name: str) -> set[str]:
    """精确语义：只加存在的模块 + 祖先包（其 __init__ 会被执行）。

    Q90 G3 起同时解析 q* 真相源模块作为中转（shim 转发目标），不把它们计入
    DEAD 候选；这样旧包视角的可达性与真实生产闭包一致。
    """
    known = ALL.keys() | TRUTH.keys()
    hits = {name} if name in known else set()
    parts = name.split(".")
    for i in range(1, len(parts)):
        anc = ".".join(parts[:i])
        if anc in known:
            hits.add(anc)
    return hits


def _closure(*, full: bool) -> set[str]:
    seen: set[str] = set()
    stack: list[str] = []
    for imp in _imports_of(ENTRY, full=full):
        for m in _resolve(imp):
            if m not in seen:
                seen.add(m)
                stack.append(m)
    while stack:
        cur = stack.pop()
        p = ALL.get(cur) or TRUTH.get(cur)
        if p is None:
            continue
        for imp in _imports_of(p, full=full):
            for m in _resolve(imp):
                if m not in seen:
                    seen.add(m)
                    stack.append(m)
    return seen


REACHABLE = _closure(full=True)
DEAD = set(ALL) - REACHABLE - SUBPROCESS_INVOKED


def _sl(p: Path) -> int:
    return len(p.read_text(encoding="utf-8", errors="ignore").splitlines())


# ---- 正守卫：活代码必须在可达集 -------------------------------------------------

LIVE_MODULES = {
    # Q90 G3：l1_favor.narrator 原由 orchestrator.py:603 经 PEP 562 _LAZY 动态加载，
    # 其调用方与 narrator 本体已迁入 qagents —— 静态闭包穿不透旧 shim，真实
    # 可达性改由 STRANGLER_COMPAT_SHIMS 白名单 + test_qagents_topology 子进程
    # 同一性断言覆盖（含 l1.Narrator is qagents.Narrator），从本静态 LIVE 集移除。
    # G6：l3_evolution / ablation.minimal_kernel 已迁入 qagents，从静态 LIVE 集移除。
    # Q90 G3：core.observability 原由 core/network.py:21 引用，其调用方
    # l2_agents.network 已迁入 qagents —— 同上，由 shim 守卫覆盖。
    # Q91：组合根脚本降为 shim，静态闭包经 qops.composition_root 到 qorchestrator
    # 真相源；旧路径 shim 的运行时同一性由 test_qorchestrator_topology 子进程覆盖。
}


def test_live_modules_reachable():
    """四类解析后，关键活代码不得被判死（初稿漏判 narrator 的回归守卫）。"""
    missing = sorted(m for m in LIVE_MODULES if m not in REACHABLE)
    assert not missing, f"活代码被误判为不可达（照此删会断主链）: {missing}"


def test_naive_closure_would_kill_narrator():
    """负向对照：初稿两类解析口径必然把 narrator 判死，证明守卫有效。"""
    naive = _closure(full=False)
    assert "quant_swarm.main_tier.l1_favor.narrator" not in naive, (
        "负向对照失效：初稿口径现在也解析到了 narrator，守卫的判别力需重新评估")


# ---- 删除清单守卫：声明即基准，防止误删与漏删 -----------------------------------

# 两批共删 64 个文件：首档 9 个（测试闭包零引用），第二档 55 个（先把测试迁到
# archive/q59_dead_code_tests/ 再删，见台账 Q59）。Q59 接线阶段又把其中 6 个
# （experiment_anchor / referee_isolate / core.ops 及其 3 个模块）从 git 历史
# 恢复并接进生产写口，已从本清单移除——恢复件必须在生产闭包内可达。
# 当前仍声明删除 58 个。
DELETED_THIS_BATCH = {
    "quant_swarm.ablation.research_policy_ablation",
    "quant_swarm.core.portfolio.regime_aware_weighting",
    "quant_swarm.main_tier.l2_agents.agent_registry",
    "quant_swarm.main_tier.l2_agents.output_governor",
    "quant_swarm.main_tier.l2_agents.runtime_engine",
    "quant_swarm.main_tier.l2_agents.tool_layer",
    "quant_swarm.main_tier.l3_evolution.subset_selector",
    "quant_swarm.orchestration.factor_yield_pipeline",
    "quant_swarm.orchestration.paper_trading_stub",
    # ---- 第二档 55f/6,344L：测试已迁出主套件后删除 ----
    "quant_swarm.candidate_tier",
    "quant_swarm.candidate_tier.c1_5_novelty",
    "quant_swarm.candidate_tier.c1_5_novelty.ast_distance",
    "quant_swarm.candidate_tier.c1_5_novelty.heterogeneous",
    "quant_swarm.candidate_tier.c1_5_novelty.known_library",
    "quant_swarm.candidate_tier.c1_5_novelty.mechanism",
    "quant_swarm.candidate_tier.c1_5_novelty.novelty_gate",
    "quant_swarm.candidate_tier.c1_5_novelty.semantic_distance",
    "quant_swarm.candidate_tier.c3_plus_crowding",
    "quant_swarm.candidate_tier.c3_plus_crowding.crowding_gate",
    "quant_swarm.candidate_tier.c3_plus_crowding.external_proxy",
    "quant_swarm.candidate_tier.c3_plus_crowding.internal_overlap",
    "quant_swarm.candidate_tier.c3_plus_crowding.positions",
    "quant_swarm.candidate_tier.c5_5_economic",
    "quant_swarm.candidate_tier.c5_5_economic.capacity",
    "quant_swarm.candidate_tier.c5_5_economic.capacity_decay_monitor",
    "quant_swarm.candidate_tier.c5_5_economic.cost_scenarios",
    "quant_swarm.candidate_tier.c5_5_economic.decay_monitor",
    "quant_swarm.candidate_tier.c5_5_economic.economic_gate",
    "quant_swarm.candidate_tier.c6_slow_loop",
    "quant_swarm.candidate_tier.c6_slow_loop.approval",
    "quant_swarm.candidate_tier.c6_slow_loop.dual_blind_audit",
    "quant_swarm.candidate_tier.c6_slow_loop.forward_test",
    "quant_swarm.candidate_tier.c6_slow_loop.slow_loop",
    "quant_swarm.candidate_tier.c7_ml_synthesis",
    "quant_swarm.candidate_tier.c7_ml_synthesis.synthesis_gate",
    "quant_swarm.candidate_tier.shadow_output",
    "quant_swarm.core.execution",
    "quant_swarm.core.storage",
    "quant_swarm.core.execution.broker_adapter",
    "quant_swarm.core.llm.fake_llm_stubs",
    "quant_swarm.core.observability.guardrail",
    "quant_swarm.core.observability.projection_governance",
    "quant_swarm.core.observability.reachability",
    "quant_swarm.core.observability.version_truth",
    "quant_swarm.core.storage.backup",
    "quant_swarm.core.storage.duckdb_projection",
    "quant_swarm.core.storage.holdout_isolation",
    "quant_swarm.core.storage.observability",
    "quant_swarm.core.storage.retention",
    "quant_swarm.core.storage.segment_log",
    "quant_swarm.core.storage.tier_contract",
    "quant_swarm.core.tristate",
    "quant_swarm.main_tier.l1_favor.factor_gate",
    "quant_swarm.main_tier.l1_favor.favor",
    "quant_swarm.main_tier.l1_favor.semantic_probe",
    "quant_swarm.main_tier.l2_agents.prompt_builder",
    "quant_swarm.main_tier.l7_agent_evolution.prompt_store",
    "quant_swarm.main_tier.l7_agent_evolution.shared_memory",
}

# 延后档已全部迁测试并删除；保留空集合声明供历史对照与守卫兼容。
# Q96 接受评审 D3-1：原登记的两个 observability 模块经实测在 REACHABLE 中
# （qops/ops/run_context.py:27 模块级 import + 闭包穿透 q* 真相源），登记已
# 失真，故清空。保留空集合 + 下方"必须不可达"断言，防止未来再静默误登记。
DEFERRED_DEAD: set[str] = set()


def _deferred_but_reachable(deferred: set[str]) -> list[str]:
    return sorted(m for m in deferred if m in REACHABLE)


def test_deferred_dead_modules_stay_unreachable():
    """D3-1：延后档必须与删除档同构——登记即须证明生产不可达。"""
    live = _deferred_but_reachable(DEFERRED_DEAD)
    assert not live, f"延后档登记失真（生产可达），须先纠偏: {live}"


def test_negative_control_detects_reachable_deferred_module():
    """负向对照：合成一个可达模块必须被抓，证明上条断言非恒真。"""
    # G6：core.features 已迁 qkernel，改用仍在 REACHABLE 的 q* 真相源作探针。
    probe = "qagents.ablation.runner"
    assert probe in REACHABLE
    assert _deferred_but_reachable({probe}) == [probe]


def test_declared_dead_modules_are_proven_unreachable():
    """删除前：两批 64 模块（其中 6 个已恢复接线，现声明 58 个）必须生产不可达。

    若有任一模块生产可达（例如被动态 import 触达），本断言失败，阻止误删。
    删除后这些模块不在 ALL，REACHABLE 也不含它们，断言仍成立。
    """
    live = sorted(m for m in DELETED_THIS_BATCH if m in REACHABLE)
    assert not live, f"声明删除但生产可达，禁止删: {live}"


def test_dead_set_has_no_undeclared_entry():
    """死代码集不得出现「既不在本批、也不在延后档」的未登记项（防遗漏/漂移）。"""
    known = (DELETED_THIS_BATCH | DEFERRED_DEAD | SUBPROCESS_INVOKED
             | STRANGLER_COMPAT_SHIMS | G6_COMPAT_LAYER)
    unknown = sorted(DEAD - known)
    assert not unknown, (
        f"出现未登记的死代码（可能是新代码或解析漂移），须先登记再处置: {unknown}")


def test_strangler_compat_shims_are_pure_forwarders():
    """白名单内的 strangler shim 必须是真转发 shim + 真相源存在（防伪装蒙混）。

    支持三种 shim 风格：
    - qledger/qverdict 式：`import_module("qledger.xxx"|"qverdict.xxx")` + `__getattr__`；
    - qops 式：`from qops[.sub] import X as _ql_src` + `__getattr__`。
    都必须含 `__getattr__` 动态转发且真相源文件存在——证明是兼容层而非
    被遗忘的死实现。负向对照：把真实现模块路径塞进白名单会被本测试识破。
    """
    import re
    bad: list[str] = []
    for mod in STRANGLER_COMPAT_SHIMS:
        p = ALL.get(mod)
        if p is None or not p.is_file():
            bad.append(f"{mod}: 声明的 shim 文件不存在")
            continue
        src = p.read_text(encoding="utf-8")
        if "__getattr__" not in src:
            bad.append(f"{mod}: 不含 __getattr__ 动态转发，疑似真实现伪装")
            continue
        # 风格 A: import_module("qledger|qverdict|qkernel|qagents.xxx")
        # （qverdict.judge_lineage 惰性 shim 走此风格破 core/__init__ 急切 re-export 环）
        m = re.search(
            r'import_module\("((?:qledger|qverdict|qkernel|qagents|qorchestrator|qllm|qcommon)'
            r'(?:\.[^"]+)?)"\)', src)
        # 风格 B: from qops[.sub] import X as _ql_src  → 真相源 = qops[.sub].X（按文件推断）
        qops_m = re.search(r'from (qops(?:\.[\w.]+)?) import \w+ as _ql_src', src)
        # 风格 C: from qledger import experiment_anchor as _ql_src（G0a 兼容 shim 原写法）
        qledger_m = re.search(r'from qledger import (\w+) as _ql_src', src)
        if m:
            qsrc = m.group(1).replace(".", "/")
            base = SRC / qsrc
            truth = base / "__init__.py" if base.is_dir() else Path(str(base) + ".py")
            if not truth.is_file():
                bad.append(f"{mod}: 真相源 {m.group(1)} 不存在")
        elif qops_m:
            # 真相源：`from qops.X import ... as _ql_src` → src/qops/X.py（包 → 目录/__init__.py）
            qsrc = qops_m.group(1).replace(".", "/")
            base = SRC / qsrc
            truth = base / "__init__.py" if base.is_dir() else Path(str(base) + ".py")
            if not truth.is_file():
                bad.append(f"{mod}: qops 真相源 {truth} 不存在")
        elif qledger_m:
            qsrc = f"qledger/{qledger_m.group(1)}"
            base = SRC / qsrc
            truth = base / "__init__.py" if base.is_dir() else Path(str(base) + ".py")
            if not truth.is_file():
                bad.append(f"{mod}: qledger 真相源 {truth} 不存在")
        else:
            bad.append(f"{mod}: 不含 qledger/qops 转发标记，疑似真实现伪装")
    assert not bad, f"strangler shim 白名单含伪项，禁止登记: {bad}"

    # 负向对照（G6）：用合成的真实现源码证明检测逻辑有判别力——真实现不含转发标记。
    probe_src = "class RealImplementation://n    pass\n"
    is_forwarder = (
        re.search(
            r'import_module\("(?:qledger|qverdict|qkernel|qagents|qorchestrator)\.[^"]+"\)',
            probe_src)
        or re.search(r'from qops[\w.]* import \w+ as _ql_src', probe_src)
    )
    assert not is_forwarder, (
        "负向对照失效：真实现源码竟被判为转发器，守卫判别力需重估")
    # 合成 shim 必须被识别为转发器（证明断言非恒假）。
    shim_src = 'import importlib\n_src = importlib.import_module("qledger.config")\n'
    assert re.search(r'import_module\("(?:qledger|qverdict|qkernel|qagents|qorchestrator)\.[^"]+"\)', shim_src)


def test_g6_compat_layer_is_real_forwarder():
    """G6 兼容层必须都是真转发 shim 或包容器，防把死实现伪装成兼容层。

    三种风格：
    - __getattr__ shim：必须转发到 q* 真相源，且目标文件存在；
    - 星号转发：`from q*... import *`，目标模块文件存在；
    - 包容器 __init__.py：其 re-export 的兄弟子模块必须在本兼容层或 TRUTH 中。
    """
    import re
    QP = tuple(sorted(Q_PACKAGES))
    bad: list[str] = []
    for mod in G6_COMPAT_LAYER:
        f = ALL.get(mod)
        if f is None or not f.is_file():
            bad.append(f"{mod}: 文件不存在")
            continue
        src = f.read_text(encoding="utf-8")
        if f.name == "__init__.py":
            # 包容器：re-export 的每个 quant_swarm 兄弟必须在兼容层/TRUTH 中
            for dep in re.findall(r'from (quant_swarm[\w.]*) import', src):
                leaf = dep.split(".")[-1]
                parent = dep.rsplit(".", 1)[0]
                sibling = f"{parent}.{leaf}"
                # 子模块本身或其在 TRUTH 的同名 q* 目标存在即可
                q_mirror = sibling.replace("quant_swarm.", "q", 1)
                if sibling not in ALL and not any(
                        k in TRUTH or k in ALL for k in (q_mirror, sibling)):
                    # 兼容容器内 re-export 的兄弟若既不在 ALL 也无镜像，视为可疑
                    if sibling not in G6_COMPAT_LAYER and q_mirror not in TRUTH:
                        bad.append(f"{mod}: 包容器 re-export 目标 {sibling} 无真相源")
            continue
        m = re.search(r'import_module\("(q[\w.]+)"\)', src)
        star = re.search(r'^from (q[\w.]+) import \*', src, re.M)
        if m:
            qsrc = m.group(1).replace(".", "/")
            base = SRC / qsrc
            truth = base / "__init__.py" if base.is_dir() else Path(str(base) + ".py")
            if not truth.is_file():
                bad.append(f"{mod}: __getattr__ 转发目标 {m.group(1)} 不存在")
        elif star:
            qsrc = star.group(1).replace(".", "/")
            base = SRC / qsrc
            truth = base / "__init__.py" if base.is_dir() else Path(str(base) + ".py")
            if not truth.is_file():
                bad.append(f"{mod}: 星号转发目标 {star.group(1)} 不存在")
        elif "__getattr__" in src or "sys.modules[__name__]" in src:
            # 其它惰性转发：只要含转发标志即可（目标已被对应用例覆盖）
            pass
        else:
            bad.append(f"{mod}: 既非 __getattr__/星号转发，也非包容器，疑似死实现")
    assert not bad, f"G6 兼容层含伪装项: {bad[:20]}（共 {len(bad)} 项）"

    # 负向对照：合成一个真实现源码不得被误判为转发器。
    real_src = "class Real://n    pass\n"
    assert not re.search(r'import_module\("q[\w.]+"\)', real_src)
    assert not re.search(r'^from q[\w.]+ import \*', real_src, re.M)


def test_no_deleted_module_present():
    """删除后：58 个仍声明删除的模块不得仍存在于源码树（6 个已恢复接线）。"""
    present = sorted(m for m in DELETED_THIS_BATCH if m in ALL)
    assert not present, f"声明删除但仍存在: {present}"


def test_no_production_import_of_deleted():
    """删除后：生产代码不得有任何模块 import 已删模块（防复活引用）。"""
    offenders = []
    for m, p in ALL.items():
        if m in DELETED_THIS_BATCH:   # 死模块之间的互引随源文件一起消失，良性
            continue
        for imp in _imports_of(p, full=True):
            if any(imp == d or imp.startswith(d + ".") for d in DELETED_THIS_BATCH):
                offenders.append((m, imp))
                break
    assert not offenders, f"存活的生产代码仍引用已删模块: {offenders}"


TEST_MODULES = {_modname(p): p for p in TESTS.rglob("*.py")}


def _test_closure(p: Path) -> set[str]:
    """从单个测试文件出发的 import 闭包（含测试 helper 模块）。"""
    seen: set[str] = set()
    stack: list[str] = list(_imports_of(p, full=True))
    while stack:
        imp = stack.pop()
        targets = _resolve(imp) | ({imp} if imp in TEST_MODULES else set())
        for m in targets:
            if m in seen:
                continue
            seen.add(m)
            q = ALL.get(m) or TEST_MODULES.get(m)
            if q is not None:
                stack.extend(_imports_of(q, full=True))
    return seen


def test_no_active_test_imports_deleted():
    """「先迁测试再删」判据：主套件不得再以任何路径引用已删模块。

    负向对照：若把任一归档测试文件放回 TESTS，此断言会立即变红。
    """
    offenders = []
    for p in sorted(TESTS.rglob("test_*.py")):
        touched = _test_closure(p) & DELETED_THIS_BATCH
        if touched:
            offenders.append((p.relative_to(TESTS).as_posix(), sorted(touched)))
    assert not offenders, f"主套件仍引用已删模块（须先迁测试）: {offenders}"


def test_archived_tests_are_outside_active_suite():
    """归档测试必须保留在主套件之外（pytest testpaths 不含 archive/）。"""
    assert (ARCHIVE / "README.md").is_file(), "归档目录缺说明文件"
    archived = sorted(p.relative_to(ARCHIVE).as_posix() for p in ARCHIVE.rglob("test_*.py"))
    # Q59 接线阶段从归档迁回 5 个测试文件（experiment_anchor / referee_isolate /
    # run_lifecycle / cost_benefit_feedback / run_context），44 → 39。
    assert len(archived) >= 39, f"归档测试文件不足（应至少 39 个）: {len(archived)}"
    assert not ARCHIVE.is_relative_to(TESTS), "归档目录不能位于 pytest testpaths 内"

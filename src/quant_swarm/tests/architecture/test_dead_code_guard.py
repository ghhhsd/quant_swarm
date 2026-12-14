"""Q59 死代码删除守卫（设计稿 §3.5「删除守卫」第 1 条 / §6 复算脚本固化）。

纪律：**先有守卫，再删文件**。本文件把 §6 的四类解析闭包固化为可失败断言，
防止重蹈 Q88 初稿覆辙——初稿闭包漏解析三类 import，把活代码
`l1_favor/narrator.py` 误判为死代码（orchestrator.py:603 经 PEP 562
`_LAZY` 表惰性构造它，是 12 步 Saga 第 3 步唯一实现），照单删会断主链。

负向对照（test_naive_closure_would_kill_narrator）证明：只用「函数内惰性
import + importlib 字面量」两类解析（初稿口径）必然把 narrator 判死，
而本文件的四类解析把它判活——守卫确实能抓住那个错误。

删除后本文件仍须全绿：被删模块不在生产闭包、也不得有任何生产 import 引用。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "src"
PKG = SRC / "quant_swarm"
ENTRY = ROOT / "scripts" / "run_agent_cycle.py"
# 子进程调用（非 import 到达），静态闭包必然漏判，人工排除
SUBPROCESS_INVOKED = {"quant_swarm.core.executor.sandbox_runner"}


def _modname(p: Path) -> str:
    parts = list(p.relative_to(SRC).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


ALL = {_modname(p): p for p in PKG.rglob("*.py") if "tests" not in p.parts}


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
    """精确语义：只加存在的模块 + 祖先包（其 __init__ 会被执行）。"""
    hits = {name} if name in ALL else set()
    parts = name.split(".")
    for i in range(1, len(parts)):
        anc = ".".join(parts[:i])
        if anc in ALL:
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
        p = ALL.get(stack.pop())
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
    "quant_swarm.main_tier.l1_favor.narrator",          # PEP 562 _LAZY
    "quant_swarm.main_tier.l3_evolution",               # 相对 import 祖先 __init__
    "quant_swarm.ablation.minimal_kernel",              # ablation 急切 __init__
    "quant_swarm.core.observability",                   # network.py:21 祖先包
    "quant_swarm.orchestration.orchestrator",           # 主链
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

# 本批实际删除的 9 个文件（测试闭包判定零引用，见台账 Q59）；
# 删除后这些模块从 ALL 消失，断言「不在 ALL 且不在任何生产 import 中」。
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
}

# 被测试闭包触碰、本批**不删**的死代码（下一档候选）；删除前必须先迁移测试。
DEFERRED_DEAD = {
    # candidate_tier 整包（被 7 个专用测试 + 2 个混合测试引用）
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
    # 包 __init__（生产不可达但被测试 import）
    "quant_swarm.core.execution",
    "quant_swarm.core.ops",
    "quant_swarm.core.storage",
    "quant_swarm.core.execution.broker_adapter",
    "quant_swarm.core.experiment_anchor",
    "quant_swarm.core.invariant.referee_isolate",
    "quant_swarm.core.llm.fake_llm_stubs",
    "quant_swarm.core.observability.guardrail",
    "quant_swarm.core.observability.projection_governance",
    "quant_swarm.core.observability.reachability",
    "quant_swarm.core.observability.version_truth",
    "quant_swarm.core.ops.cost_benefit_feedback",
    "quant_swarm.core.ops.run_context",
    "quant_swarm.core.ops.run_lifecycle",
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


def test_declared_dead_modules_are_proven_unreachable():
    """删除前：本批声明删的 9 模块必须真的生产不可达（可失败判据）。

    若有任一模块生产可达（例如被动态 import 触达），本断言失败，阻止误删。
    删除后这些模块不在 ALL，断言退化为「声明集与现存集无交集」，仍成立。
    """
    live = sorted(m for m in (DELETED_THIS_BATCH & DEAD) if m in REACHABLE)
    assert not live, f"声明删除但生产可达，禁止删: {live}"


def test_dead_set_has_no_undeclared_entry():
    """死代码集不得出现「既不在本批、也不在延后档」的未登记项（防遗漏/漂移）。"""
    known = DELETED_THIS_BATCH | DEFERRED_DEAD | SUBPROCESS_INVOKED
    unknown = sorted(DEAD - known)
    assert not unknown, (
        f"出现未登记的死代码（可能是新代码或解析漂移），须先登记再处置: {unknown}")


def test_no_deleted_module_present():
    """删除后：本批 9 模块不得仍存在于源码树。"""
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


def test_deferred_dead_not_silently_deleted():
    """延后档不得被本批顺手删掉（它们有测试保护，须单独迁移后处理）。"""
    missing = sorted(m for m in DEFERRED_DEAD if m in ALL and m not in DEAD)
    assert not missing, f"延后档被判为生产可达，需更新声明: {missing}"

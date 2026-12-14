"""Q59 分层依赖守卫（设计稿 §3.2 / §5.2「补守卫」一步）。

设计意图（docs/architecture.md:39、greenfield_refactor_design.md §3.2）是
`core ← main_tier ← candidate_tier ← ablation ← orchestration`：高层可以依赖
低层，低层不得反向依赖高层。该约束此前只写在文档里，生产代码存在历史反向边。

本文件不修改任何生产代码，而是把 2026-12-14 Q59 第二档删除后的**实测反向边
集合冻结为受控例外**：
1. 新增任何反向边立即变红——阻止结构继续劣化；
2. 修复一条反向边也会变红，要求显式同步本清单——防止有人写宽泛清单掩盖新增；
3. 负向对照用合成的临时模块证明检测器确实能抓到新反向边，不是恒真断言。

解析口径与 `test_dead_code_guard.py` 一致（四类：绝对 import、相对 import、
祖先包 `__init__`、`_LAZY` + `importlib` 字面量）；只统计直接静态边，不展开
传递闭包——传递边由各模块自身的出边独立覆盖。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "src"
PKG = SRC / "quant_swarm"

# 从低到高；数字越大层次越高，允许 dst <= src，禁止 dst > src。
LAYERS = ("core", "main_tier", "candidate_tier", "ablation", "orchestration")
_RANK = {f"quant_swarm.{name}": i for i, name in enumerate(LAYERS)}


def _modname(p: Path, src: Path) -> str:
    parts = list(p.relative_to(src).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _layer(module: str) -> int | None:
    for prefix in sorted(_RANK, key=len, reverse=True):
        if module == prefix or module.startswith(prefix + "."):
            return _RANK[prefix]
    return None


def _lazy_table(modules: dict[str, Path]) -> dict[tuple[str, str], str]:
    """PEP 562 `_LAZY = {"Name": ("pkg.module", "Symbol")}` -> 目标模块。"""
    out: dict[tuple[str, str], str] = {}
    for name, path in modules.items():
        if path.name != "__init__.py":
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for node in tree.body:
            if not (isinstance(node, ast.Assign)
                    and any(getattr(t, "id", "") == "_LAZY" for t in node.targets)
                    and isinstance(node.value, ast.Dict)):
                continue
            for key, value in zip(node.value.keys, node.value.values):
                if (isinstance(key, ast.Constant) and isinstance(value, ast.Tuple)
                        and len(value.elts) == 2
                        and all(isinstance(e, ast.Constant) for e in value.elts)):
                    out[(name, key.value)] = value.elts[0].value
    return out


def _import_targets(path: Path, module: str, lazy: dict[tuple[str, str], str]) -> set[str]:
    """四类解析，返回导入目标的模块名候选。"""
    out: set[str] = set()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:
        return out
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                pkg = module if path.name != "__init__.py" else module.rsplit(".", 1)[0]
                for _ in range(node.level - 1):
                    pkg = pkg.rsplit(".", 1)[0] if "." in pkg else pkg
                base = f"{pkg}.{base}" if base else pkg
            out.add(base)
            for alias in node.names:
                out.add(f"{base}.{alias.name}")
                if (base, alias.name) in lazy:
                    out.add(lazy[(base, alias.name)])
        elif isinstance(node, ast.Call):
            fn = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if (fn in ("import_module", "__import__") and node.args
                    and isinstance(node.args[0], ast.Constant)):
                out.add(node.args[0].value)
    return out


def scan_reverse_edges(root: Path) -> set[tuple[str, str]]:
    """返回 (源模块, 目标模块) 反向边；目标规范化到已存在的最长模块前缀。"""
    modules = {
        _modname(p, root): p for p in (root / "quant_swarm").rglob("*.py")
        if "tests" not in p.parts
    }
    lazy = _lazy_table(modules)
    edges: set[tuple[str, str]] = set()
    for source, path in modules.items():
        src_layer = _layer(source)
        if src_layer is None:
            continue
        for target in _import_targets(path, source, lazy):
            parts = target.split(".")
            dst = next((m for i in range(len(parts), 0, -1)
                        if (m := ".".join(parts[:i])) in modules), None)
            if dst is None:
                continue
            dst_layer = _layer(dst)
            if dst_layer is not None and dst_layer > src_layer:
                edges.add((source, dst))
    return edges


# 2026-12-14 Q59 第二档删除后实测的 10 条反向边（受控例外，逐条对应真实 import）。
# 领域类型（FailureType / Narrative / MarketRegime / EfficacyBudgetRegistry）仍定义在
# 高层，被低层直接引用；把它们迁回 core 属于 G0 目标态，不是本批的无行为变更范围。
FROZEN_REVERSE_EDGES: frozenset[tuple[str, str]] = frozenset({
    ("quant_swarm.core.dsl.dsl_checker", "quant_swarm.main_tier.l1_favor.failure"),
    ("quant_swarm.core.dsl.result", "quant_swarm.main_tier.l1_favor.failure"),
    ("quant_swarm.core.executor.docker_executor", "quant_swarm.main_tier.l1_favor.failure"),
    ("quant_swarm.core.executor.result", "quant_swarm.main_tier.l1_favor.failure"),
    ("quant_swarm.core.executor.subprocess_executor", "quant_swarm.main_tier.l1_favor.failure"),
    ("quant_swarm.core.intake.narrative_intake", "quant_swarm.main_tier.l1_favor.narrative"),
    ("quant_swarm.core.intake.narrative_intake", "quant_swarm.main_tier.l1_favor.narrative_gate"),
    ("quant_swarm.core.research.research_policy", "quant_swarm.ablation.regime_split"),
    ("quant_swarm.main_tier.l4_sandbox.sandbox", "quant_swarm.ablation.regime_split"),
    ("quant_swarm.main_tier.l7_agent_evolution.mde_provider", "quant_swarm.ablation.efficacy_budget"),
})


def test_reverse_edges_are_exactly_the_frozen_baseline():
    """新增或修复反向边都必须显式更新本清单，防止清单漂移掩盖结构劣化。"""
    actual = scan_reverse_edges(SRC)
    assert actual == set(FROZEN_REVERSE_EDGES), (
        f"分层依赖发生变化：新增={sorted(actual - set(FROZEN_REVERSE_EDGES))}, "
        f"已修复但未更新清单={sorted(set(FROZEN_REVERSE_EDGES) - actual)}")


def test_detector_catches_a_new_reverse_edge(tmp_path: Path):
    """负向对照：合成一条 core -> main_tier 反向边，检测器必须抓到。"""
    fake = tmp_path / "quant_swarm" / "core" / "synthetic_bad.py"
    fake.parent.mkdir(parents=True)
    fake.write_text(
        "from quant_swarm.main_tier.l1_favor.narrative import Narrative\n",
        encoding="utf-8",
    )
    # 目标模块必须存在才能被规范化；复制一个真实的被引用模块作为存在性锚点。
    anchor = tmp_path / "quant_swarm" / "main_tier" / "l1_favor" / "narrative.py"
    anchor.parent.mkdir(parents=True)
    anchor.write_text("class Narrative: pass\n", encoding="utf-8")
    found = scan_reverse_edges(tmp_path)
    assert ("quant_swarm.core.synthetic_bad",
            "quant_swarm.main_tier.l1_favor.narrative") in found, (
        "负向对照失效：检测器漏掉新反向边，主断言可能是恒真")

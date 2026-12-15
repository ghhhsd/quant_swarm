"""G3 收尾批目标拓扑守卫（Q90）：qorchestrator 控制流包的物理边界与 shim 同一性。

设计稿 §3.2：qorchestrator 职责 = 12 步 Saga、Effect 边界、cursor/补偿栈投影；
strangler 过渡态下 `orchestration/*` 旧路径保留薄 shim。

锁死不变量：
1. qorchestrator 是真相源：4 实现文件物理存在且非空壳，12 步注册完整；
2. 只可依赖下层 q* 包 + 显式登记的 qs_other 横切模块，不得 import 旧 shim
   路径（qorchestrator/orchestration.contract 自身除外）或上层 qops；
3. 4 个旧路径 shim 与真相源对象/函数同一（子进程两种冷启动顺序）；
4. G3 行为判据仍成立：强类型契约拒未知字段、裸 Panel 不伪造数据 hash。
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]  # .../src
_Q = _SRC / "qorchestrator"
_O = _SRC / "quant_swarm" / "orchestration"

# qs_other 横切辅助：非 q* 层、被多个角色共享（与 qops/qkernel 的过渡态例外同口径）。
_ALLOWED_LEGACY = (
    "quant_swarm.ablation.",
    "quant_swarm.core.config",
    "quant_swarm.core.context.assembler",
    "quant_swarm.core.intake",
    "quant_swarm.core.llm",
    "quant_swarm.core.memory.factor_memory",
    "quant_swarm.core.research.research_policy",
    "quant_swarm.core.session.manager",
    "quant_swarm.core.skill",
    "quant_swarm.core.stats",
    "quant_swarm.core.taxonomy",
    "quant_swarm.core.threshold_commit",
    "quant_swarm.main_tier.l5_vag",
    "quant_swarm.main_tier.l6_skillstore",
)
_UPPER = ("qops",)


def _imports_of(path: Path) -> list[str]:
    out: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(("." * node.level) + node.module)
    return out


def test_qorchestrator_is_real_source_with_twelve_saga_steps():
    expected = {"__init__.py", "contract.py", "orchestrator.py", "run_single_round.py"}
    names = {p.name for p in _Q.glob("*.py")}
    assert expected <= names, f"qorchestrator 缺实现文件: {expected - names}"
    src = (_Q / "orchestrator.py").read_text(encoding="utf-8")
    assert "class Orchestrator" in src
    assert "class SagaExecutor" in src
    assert src.count("saga.add_step(") == 12, "12 步 Saga 注册数漂移"
    assert "class ResearchContext" in (_Q / "contract.py").read_text(encoding="utf-8")


def test_qorchestrator_import_boundary_is_explicit():
    offenders: dict[str, list[str]] = {}
    for p in _Q.rglob("*.py"):
        bad = []
        for mod in _imports_of(p):
            if any(mod == q or mod.startswith(q + ".") for q in _UPPER):
                bad.append(mod)
            if mod.startswith("quant_swarm.") and not any(
                mod == a or mod.startswith(a) for a in _ALLOWED_LEGACY
            ):
                bad.append(mod)
        if bad:
            offenders[str(p.relative_to(_Q))] = bad
    assert not offenders, f"qorchestrator 越界依赖: {offenders}"


def test_detector_catches_synthetic_bad_import(tmp_path: Path):
    bad = tmp_path / "synthetic.py"
    bad.write_text(
        "from qops import RunMode\n"
        "from quant_swarm.orchestration.orchestrator import Orchestrator\n",
        encoding="utf-8",
    )
    mods = _imports_of(bad)
    assert any(m.startswith("qops") for m in mods)
    assert any(m.startswith("quant_swarm.orchestration") for m in mods), (
        "负向对照失效：检测器漏掉旧路径/上层 import")


_SNIPPET = r"""
import importlib, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))
mode = sys.argv[2]
if mode == "q_first":
    import qorchestrator
    import quant_swarm.orchestration.orchestrator as o_orc
else:
    import quant_swarm.orchestration.orchestrator as o_orc
    import qorchestrator
import quant_swarm.orchestration as o_pkg
# 与旧包语义一致：先取 re-export 的函数；随后 import 同名子模块会把包属性
# 覆盖为模块对象，断言必须在那之前取值。
_pkg_rsr = o_pkg.run_single_round
assert _pkg_rsr is qorchestrator.run_single_round
import quant_swarm.orchestration.contract as o_contract
import quant_swarm.orchestration.run_single_round as o_rsr
q_orc = importlib.import_module("qorchestrator.orchestrator")
q_contract = importlib.import_module("qorchestrator.contract")
assert o_orc.Orchestrator is q_orc.Orchestrator
assert o_orc.SagaExecutor is q_orc.SagaExecutor
assert o_orc.NO_COMPENSATION is q_orc.NO_COMPENSATION
assert o_contract.ResearchContext is q_contract.ResearchContext
assert o_rsr.run_single_round is qorchestrator.run_single_round
# G3 行为判据：契约拒未知字段；裸 Panel 不伪造数据版本 hash。
from qorchestrator.contract import ResearchContext, UnknownContextFieldError
try:
    ResearchContext.from_kwargs({"typo_key": 1})
except UnknownContextFieldError:
    pass
else:
    raise AssertionError("未知契约字段未拒")
assert q_orc.resolve_data_version_hash({"panel": None}) == ""
print("QORCHESTRATOR_OK")
"""


def test_shim_identity_and_criteria_both_cold_start_orders():
    import sys as _sys

    for mode in ("q_first", "old_first"):
        proc = subprocess.run(
            [_sys.executable, "-c", _SNIPPET, str(_SRC), mode],
            capture_output=True, text=True, timeout=90,
        )
        assert proc.returncode == 0, (
            f"qorchestrator 判据子进程失败 ({mode}, rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        assert "QORCHESTRATOR_OK" in proc.stdout

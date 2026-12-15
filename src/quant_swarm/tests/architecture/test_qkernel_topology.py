"""G2 目标拓扑守卫（Q89/Q90）：qkernel 研究计算包的物理边界与 shim 同一性。

设计稿 §3.2：qkernel 职责 = DSL→AST→沙箱、因子求值、组合与成本。
当前 strangler 进度（Q90）：cost 子包已落地（零外部依赖纯函数），backtest/
portfolio/dsl/executor 后续批次迁入。

锁死不变量：
1. qkernel.cost 是真相源：6 实现模块物理存在且非空壳；
2. qkernel 运行时零 quant_swarm / 上层 q* import（负向对照：合成违规必被抓到）；
3. 旧路径 core.cost 6 shim 与真相源对象同一（子进程隔离）；
4. 生产链（backtest/portfolio 经旧 shim）解析到 qkernel.cost 真相源。
"""
from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]  # .../src
_QKERNEL = _SRC / "qkernel"
_EXPECTED_COST = {"__init__.py", "scenario.py", "cost_model.py",
                  "sensitivity.py", "capacity.py", "honesty.py"}


def _imports_of(path: Path) -> list[str]:
    out: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(("." * node.level) + node.module)
    return out


def test_qkernel_cost_is_real_source():
    names = {p.name for p in (_QKERNEL / "cost").glob("*.py")}
    assert _EXPECTED_COST <= names, f"qkernel.cost 缺模块: {_EXPECTED_COST - names}"
    src = (_QKERNEL / "cost/cost_model.py").read_text(encoding="utf-8")
    assert "class CostModel" in src, "qkernel.cost.cost_model 不含实现（疑似空壳）"
    assert "def apply_costs" in src


def test_qkernel_has_no_cross_package_import():
    offenders: dict[str, list[str]] = {}
    for p in _QKERNEL.rglob("*.py"):
        bad = [m for m in _imports_of(p)
               if m.startswith("quant_swarm")
               or any(m == q or m.startswith(q + ".")
                      for q in ("qops", "qorchestrator", "qagents", "qverdict"))]
        if bad:
            offenders[str(p.relative_to(_QKERNEL))] = bad
    assert not offenders, f"qkernel 越界依赖: {offenders}"


def test_detector_catches_synthetic_bad_import(tmp_path: Path):
    bad = tmp_path / "synthetic.py"
    bad.write_text(
        "from quant_swarm.core.cost import CostModel\n"
        "from qagents import NarrativeAgent\n", encoding="utf-8")
    mods = _imports_of(bad)
    assert any(m.startswith("quant_swarm") for m in mods)
    assert any(m.startswith("qagents") for m in mods), (
        "负向对照失效：检测器漏掉上层 q* import")


_SNIPPET = r"""
import sys, importlib
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))
import qkernel
import qkernel.cost as qc
# 旧路径 core.cost 包级 + 5 子模块 shim 同一
import quant_swarm.core.cost as oc
assert oc.CostModel is qc.CostModel and oc.apply_costs is qc.apply_costs
for m in ["scenario", "cost_model", "sensitivity", "capacity", "honesty"]:
    o = importlib.import_module("quant_swarm.core.cost." + m)
    q = importlib.import_module("qkernel.cost." + m)
    for name in getattr(q, "__all__", []):
        assert getattr(o, name) is getattr(q, name), f"{m}.{name} 不同一"
# qkernel 顶层惰性聚合与子模块同一
for name in qkernel.__all__:
    assert getattr(qkernel, name) is getattr(qc, name), f"qkernel.{name} 不同一"
# 生产链：backtest/portfolio 经旧 shim 解析到 qkernel.cost 真相源
import quant_swarm.core.backtest.batch_backtest as bb
assert bb.CostModel is qc.CostModel and bb.get_scenario is qc.get_scenario
import quant_swarm.core.portfolio.portfolio_builder as pb
assert pb.CostModel is qc.CostModel
# G2 判据：成本模型纯函数可独立计算（零 quant_swarm 依赖已在静态守卫验证）
assert qc.CostModel is not None and qc.apply_costs is not None
assert len(qc.all_scenarios()) > 0, "成本情景表为空"
print("QKERNEL_OK")
"""


def test_shim_identity_and_production_chain():
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", _SNIPPET, str(_SRC)],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, (
        f"qkernel 判据子进程失败 (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    assert "QKERNEL_OK" in proc.stdout

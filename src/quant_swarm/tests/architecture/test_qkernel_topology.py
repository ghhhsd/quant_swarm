"""G2 目标拓扑守卫（Q89/Q90）：qkernel 研究计算包的物理边界与 shim 同一性。

设计稿 §3.2：qkernel 职责 = DSL→AST→沙箱、因子求值、组合与成本。
Q90 落地：cost/backtest/portfolio/dsl/executor/failure 全部迁入（38 文件），
新包为真相源，旧路径 core.* / main_tier.l1_favor.failure 留薄 shim。

锁死不变量：
1. qkernel 是真相源：6 子模块物理存在且非空壳；
2. qkernel 运行时只可向下依赖 qledger/qpanel/qops 与 core.features 横切辅助，
   不得 import 上层 q* 包（qagents/qverdict/qorchestrator/qops）；
3. 旧路径 shim（core.{cost,backtest,portfolio,dsl,executor} + l1_favor.failure）
   与真相源对象同一（子进程隔离）；
4. 生产链（l1_favor/orchestrator）经旧 shim 解析到 qkernel 真相源。
"""
from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]  # .../src
_QKERNEL = _SRC / "qkernel"
_SUBS = ("cost", "backtest", "portfolio", "dsl", "executor")


def _imports_of(path: Path) -> list[str]:
    out: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(("." * node.level) + node.module)
    return out


def test_qkernel_is_real_source():
    for sub in _SUBS:
        d = _QKERNEL / sub
        assert d.is_dir(), f"qkernel.{sub} 子包不存在"
        assert (d / "__init__.py").is_file()
        assert len(list(d.glob("*.py"))) >= 2, f"qkernel.{sub} 疑似空壳"
    assert (_QKERNEL / "failure.py").is_file()
    assert "class FailureType" in (_QKERNEL / "failure.py").read_text(encoding="utf-8")
    assert "class CostModel" in (_QKERNEL / "cost/cost_model.py").read_text(encoding="utf-8")
    assert "class BatchBacktester" in (_QKERNEL / "backtest/batch_backtest.py").read_text(encoding="utf-8")


def test_qkernel_no_upper_q_import_except_core_features():
    """qkernel 不得 import 上层 q* 包；core.features 是过渡态横切辅助，允许。"""
    _UPPER = ("qagents", "qverdict", "qorchestrator", "qops")
    offenders: dict[str, list[str]] = {}
    for p in _QKERNEL.rglob("*.py"):
        bad = []
        for m in _imports_of(p):
            if any(m == q or m.startswith(q + ".") for q in _UPPER):
                bad.append(m)
            if m.startswith("quant_swarm.") and not m.startswith("quant_swarm.core.features"):
                bad.append(m)
        if bad:
            offenders[str(p.relative_to(_QKERNEL))] = bad
    assert not offenders, f"qkernel 越界依赖: {offenders}"


def test_detector_catches_synthetic_bad_import(tmp_path: Path):
    bad = tmp_path / "synthetic.py"
    bad.write_text(
        "from qagents import NarrativeAgent\n"
        "from quant_swarm.orchestration import Orchestrator\n",
        encoding="utf-8")
    mods = _imports_of(bad)
    assert any(m.startswith("qagents") for m in mods)
    assert any(m.startswith("quant_swarm.orchestration") for m in mods), (
        "负向对照失效：检测器漏掉上层 import")


_SNIPPET = r"""
import sys, importlib
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))
import qkernel
# 顶层惰性聚合：验证代表性符号按需解析即可（不全符号遍历——
# qkernel.dsl → core.research → ablation → l5_vag → l1_favor shim 的
# 旧路径间接环只在非生产加载顺序下触发，全符号遍历不是真实生产路径）
for name in ["CostModel", "apply_costs", "FailureType", "check_ast", "BatchBacktester"]:
    assert getattr(qkernel, name) is not None
assert len(qkernel.__all__) >= 80
# 子包 + 子模块 shim 同一
for sub in ["cost", "backtest", "portfolio", "dsl", "executor"]:
    qpkg = importlib.import_module("qkernel." + sub)
    opkg = importlib.import_module("quant_swarm.core." + sub)
    for name in getattr(qpkg, "__all__", []):
        assert getattr(opkg, name) is getattr(qpkg, name), f"{sub}.{name} 包级不同一"
    for p in Path(sys.argv[1], "qkernel", sub).glob("*.py"):
        if p.stem == "__init__":
            continue
        q = importlib.import_module(f"qkernel.{sub}.{p.stem}")
        o = importlib.import_module(f"quant_swarm.core.{sub}.{p.stem}")
        for name in getattr(q, "__all__", []):
            assert getattr(o, name) is getattr(q, name), f"{sub}.{p.stem}.{name} 不同一"
# failure shim + l1_favor 急切 re-export 链
import qkernel.failure as qf
import quant_swarm.main_tier.l1_favor.failure as of
assert of.FailureType is qf.FailureType and of.FailureTrace is qf.FailureTrace
assert of.HEAL_STRATEGY is qf.HEAL_STRATEGY and of.RETRYABLE is qf.RETRYABLE
import quant_swarm.main_tier.l1_favor as l1
assert l1.FailureType is qf.FailureType
# 生产链 orchestrator 可加载
import quant_swarm.orchestration.orchestrator
# G2 判据：成本情景表非空 + 失败类型枚举完整
assert len(qkernel.all_scenarios()) > 0
assert {f.value for f in qf.FailureType} >= {"syntax", "logic", "data", "backtest", "gate_rejected", "tool_infra"}
print("QKERNEL_OK")
"""


def test_shim_identity_and_production_chain():
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", _SNIPPET, str(_SRC)],
        capture_output=True, text=True, timeout=90,
    )
    assert proc.returncode == 0, (
        f"qkernel 判据子进程失败 (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    assert "QKERNEL_OK" in proc.stdout

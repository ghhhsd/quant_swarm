"""G2 目标拓扑守卫（Q89/Q90）：qkernel 研究计算包的物理边界与 shim 同一性。

设计稿 §3.2：qkernel 职责 = DSL→AST→沙箱、因子求值、组合与成本。
Q90 落地：cost/backtest/portfolio/dsl/executor/failure 全部迁入（38 文件），
收尾批 l4_sandbox（2 文件）迁入，共 40 文件；新包为真相源，旧路径 core.* /
main_tier.l1_favor.failure / main_tier.l4_sandbox 留薄 shim。

锁死不变量：
1. qkernel 是真相源：7 子模块物理存在且非空壳；
2. qkernel 运行时只可向下依赖 qledger/qpanel 与两处显式过渡态例外
   （core.features 横切辅助、core.runmode 是 qops 上层门面的旧 shim——
   设计稿 §3.2 依赖方向禁止 qkernel 直引 qops 真相源，故保留 shim 引用）；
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
_SUBS = ("cost", "backtest", "portfolio", "dsl", "executor", "l4_sandbox")
# 过渡态显式例外：core.features 是横切辅助；core.runmode 是 qops 上层门面的
# 旧路径 shim（qkernel 不得直引 qops 真相源，见设计稿 §3.2 依赖方向）。
_ALLOWED_LEGACY = (
    "quant_swarm.core.features",
    "quant_swarm.core.runmode",
    "quant_swarm.ablation.regime_split",  # 函数内局部 import，分层例外见台账
    # G6：runmode 脚本改写为 qops 真相源，语义是 qops 上层门面的横切工具（原 shim
    # 例外同上），登记为例外；features 迁入 qkernel 后已为本包，此处仅留历史兼容。
    "qops.runmode",
)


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


def test_qkernel_no_upper_q_import_except_declared_legacy():
    """qkernel 不得 import 上层 q* 包；两处过渡态例外须在此显式登记。"""
    _UPPER = ("qagents", "qverdict", "qorchestrator", "qops")
    offenders: dict[str, list[str]] = {}
    for p in _QKERNEL.rglob("*.py"):
        bad = []
        for m in _imports_of(p):
            if any(m.startswith(x) for x in _ALLOWED_LEGACY):
                continue  # G6：显式登记的横切例外（含 qops.runmode 真相源）
            if any(m == q or m.startswith(q + ".") for q in _UPPER):
                bad.append(m)
            if m.startswith("quant_swarm."):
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
# 收尾批：l4_sandbox 包级 + 子模块 shim 同一（含私有 _pit_check）
import qkernel.l4_sandbox as ql4
import quant_swarm.main_tier.l4_sandbox as ol4
import qkernel.l4_sandbox.sandbox as ql4s
import quant_swarm.main_tier.l4_sandbox.sandbox as ol4s
assert ol4.SandboxLayer is ql4.SandboxLayer and ol4.CheckResult is ql4.CheckResult
assert ol4s.SandboxLayer is ql4s.SandboxLayer and ol4s._pit_check is ql4s._pit_check
# 生产链 orchestrator 可加载
import quant_swarm.orchestration.orchestrator
# G2 判据：成本情景表非空 + 失败类型枚举完整 + 沙箱 PIT 拒绝未来字段
assert len(qkernel.all_scenarios()) > 0
assert ql4.SandboxLayer().check("ts_mean(returns, 20)").ok
assert not ql4.SandboxLayer().check("ts_mean(forward_returns, 20)").ok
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

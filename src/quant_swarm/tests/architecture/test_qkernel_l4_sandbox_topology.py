"""G2 收尾批目标拓扑守卫（Q90）：l4_sandbox 迁入 qkernel 后的物理边界与 shim 同一性。

设计稿 §3.2：qkernel 职责 = DSL→AST→沙箱、因子求值、组合与成本；
`main_tier/l4_sandbox` 是沙箱门面，随 G2 全量一并下沉。

锁死不变量：
1. qkernel.l4_sandbox 是真相源，旧路径 main_tier.l4_sandbox 是薄 shim；
2. 沙箱只可依赖 qkernel 自身 + 三处显式过渡态例外（core.features 横切、
   core.runmode 为 qops 上层门面的旧 shim、ablation.regime_split 函数内横切）；
3. 旧路径包级/子模块（含私有 `_pit_check`）与真相源对象同一（子进程冷启动）；
4. G2 行为判据仍成立：合法表达式放行、未来字段拒绝、运行时标记不丢失。
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]  # .../src
_Q_L4 = _SRC / "qkernel" / "l4_sandbox"
_O_L4 = _SRC / "quant_swarm" / "main_tier" / "l4_sandbox"

# 显式过渡态例外；每项理由见 qkernel/l4_sandbox/sandbox.py 顶部注释。
_ALLOWED = (
    "qkernel",
    "quant_swarm.core.features",
    "quant_swarm.core.runmode",
    "quant_swarm.ablation.regime_split",
    # G6：features/regime_split 迁入 qkernel 真相源，runmode 脚本改写为 qops 真相源。
    # qops.runmode 是 qops 上层门面的横切工具（原 shim 例外同上），语义未变，登记为例外。
    "qops.runmode",
    "qkernel.features",
    "qkernel.ablation.regime_split",
)
_UPPER = ("qagents", "qverdict", "qorchestrator", "qops")


def _imports_of(path: Path) -> list[str]:
    out: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(("." * node.level) + node.module)
    return out


def test_l4_sandbox_is_real_source_with_thin_compat_shim():
    assert (_Q_L4 / "sandbox.py").is_file()
    assert "class SandboxLayer" in (_Q_L4 / "sandbox.py").read_text(encoding="utf-8")
    assert "class CheckResult" in (_Q_L4 / "sandbox.py").read_text(encoding="utf-8")
    for rel in ("__init__.py", "sandbox.py"):
        text = (_O_L4 / rel).read_text(encoding="utf-8")
        assert 'import_module("qkernel.l4_sandbox' in text, f"{rel} 不是转发 shim"


def test_l4_sandbox_import_boundary_is_explicit():
    offenders: dict[str, list[str]] = {}
    for p in _Q_L4.rglob("*.py"):
        bad = []
        for mod in _imports_of(p):
            # G6：显式登记在 _ALLOWED 的 q* 横切模块（如 qops.runmode）优先豁免
            allowed = any(mod == a or mod.startswith(a + ".") for a in _ALLOWED)
            if allowed:
                continue
            if any(mod == q or mod.startswith(q + ".") for q in _UPPER):
                bad.append(mod)
            if mod.startswith("quant_swarm."):
                bad.append(mod)
        if bad:
            offenders[str(p.relative_to(_Q_L4))] = bad
    assert not offenders, f"l4_sandbox 越界依赖: {offenders}"


def test_detector_catches_synthetic_bad_import(tmp_path: Path):
    bad = tmp_path / "synthetic.py"
    bad.write_text(
        "from qops import RunMode\n"
        "from quant_swarm.orchestration import Orchestrator\n",
        encoding="utf-8",
    )
    mods = _imports_of(bad)
    assert any(m.startswith("qops") for m in mods)
    assert any(m.startswith("quant_swarm.orchestration") for m in mods), (
        "负向对照失效：检测器漏掉上层 import")


_SNIPPET = r"""
import sys, importlib
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))
import qkernel.l4_sandbox as q_l4
import quant_swarm.main_tier.l4_sandbox as o_l4
import qkernel.l4_sandbox.sandbox as q_s
import quant_swarm.main_tier.l4_sandbox.sandbox as o_s
assert o_l4.SandboxLayer is q_l4.SandboxLayer
assert o_l4.CheckResult is q_l4.CheckResult
assert o_s.SandboxLayer is q_s.SandboxLayer
assert o_s._pit_check is q_s._pit_check, "私有 _pit_check 未随 shim 转发"
# 过渡态 core.runmode shim 仍解析到 qops 真相源（零行为变更）
import quant_swarm.core.runmode as orm
import qops
assert orm.RunMode is qops.RunMode
# G2 判据：合法表达式放行；未来字段被拒；执行结果带世界标记
layer = q_l4.SandboxLayer()
assert layer.check("ts_mean(returns, 20)").ok
assert not layer.check("ts_mean(forward_returns, 20)").ok
res = layer.execute("__import__('os')", {"returns": None})
assert not res.ok and res.run_mode == "real"
print("QKERNEL_L4_OK")
"""


def test_shim_identity_and_g2_criteria_cold_start():
    proc = subprocess.run(
        [sys.executable, "-c", _SNIPPET, str(_SRC)],
        capture_output=True, text=True, timeout=90,
    )
    assert proc.returncode == 0, (
        f"l4_sandbox 判据子进程失败 (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    assert "QKERNEL_L4_OK" in proc.stdout

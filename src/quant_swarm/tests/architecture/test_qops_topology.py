"""G5 目标拓扑守卫（Q89/Q90）：qops 运维门面包的物理边界与 shim 同一性。

设计稿 §3.2：qops 职责 = run 身份 / 模式门控 / 成本 / trace / 调度，依赖方向
位于 qorchestrator 之后。strangler 过渡态下 qops 不得 import 上层 q* 包
（qorchestrator/qkernel/qagents/qverdict），只可向下依赖 qledger/qpanel 与
两处横切辅助（core.llm.cost_tracker / core.observability.tracer）。
**唯一例外是 `composition_root.py`**：Q91 把生产组合根从脚本收编进 qops，
入口层按定义必须装配所有层；该例外按文件名钉死，其余模块新增反向 import
一律红（负向对照仍覆盖 detector 本身）。

锁死不变量：
1. qops 是真相源：9 个模块（8 运维模块 + 1 组合根入口）物理存在且非空壳；
2. 除入口层外 qops 零上层 q* import（负向对照：合成上层 import 必被抓到）；
3. 旧路径 7 个 shim 与真相源对象同一（子进程隔离，避开包属性覆盖污染）；
4. G5 行为判据仍成立：STUB 成本 Unavailable、REAL 声明缺 stub_backend 拒、
   运行身份跨锚点不可比场景由既有测试覆盖，这里锁模式门控与成本三态。
"""
from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]  # .../src
_QOPS = _SRC / "qops"

_EXPECTED = {
    "__init__.py", "runmode.py", "run_identity.py", "research_mode.py",
    "composition_root.py",
    "ops/__init__.py", "ops/run_context.py", "ops/run_lifecycle.py",
    "ops/cost_benefit_feedback.py",
}
_ENTRY_MODULE = "composition_root.py"
_UPPER_Q = ("qorchestrator", "qkernel", "qagents", "qverdict")


def _imports_of(path: Path) -> list[str]:
    out: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(("." * node.level) + node.module)
    return out


def test_qops_is_real_source():
    names = {str(p.relative_to(_QOPS)).replace("\\", "/") for p in _QOPS.rglob("*.py")}
    assert _EXPECTED <= names, f"qops 缺实现模块: {_EXPECTED - names}"
    assert "class RunMode" in (_QOPS / "runmode.py").read_text(encoding="utf-8")
    assert "class RunIdentity" in (_QOPS / "run_identity.py").read_text(encoding="utf-8")
    assert "class RunContext" in (_QOPS / "ops/run_context.py").read_text(encoding="utf-8")
    assert "class RunCheckpoint" in (_QOPS / "ops/run_lifecycle.py").read_text(encoding="utf-8")


def test_qops_never_imports_upper_q_packages():
    offenders: dict[str, list[str]] = {}
    exempted = 0
    for p in _QOPS.rglob("*.py"):
        rel = str(p.relative_to(_QOPS))
        bad = [m for m in _imports_of(p)
               if any(m == q or m.startswith(q + ".") for q in _UPPER_Q)]
        if bad and rel == _ENTRY_MODULE:
            exempted += 1  # 组合根是唯一允许装配全层的入口
        elif bad:
            offenders[rel] = bad
    assert not offenders, f"qops 反向依赖上层 q* 包: {offenders}"
    assert exempted == 1, (
        f"入口层例外未生效或异常扩散（命中 {exempted} 个）")


def test_detector_catches_synthetic_upper_import(tmp_path: Path):
    bad = tmp_path / "synthetic.py"
    bad.write_text("from qorchestrator import Orchestrator\n", encoding="utf-8")
    mods = _imports_of(bad)
    assert any(m.startswith("qorchestrator") for m in mods), (
        "负向对照失效：检测器漏掉上层 q* import")


_SNIPPET = r"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))  # src 根
import qops
# 7 个旧路径 shim 对象同一
import quant_swarm.core.runmode as orm
assert orm.RunMode is qops.RunMode and orm.RuntimeMode is qops.RuntimeMode
import quant_swarm.core.run_identity as ori
assert ori.RunIdentity is qops.RunIdentity
import quant_swarm.core.research_mode as orsm
assert orsm.trial_mode_for is qops.trial_mode_for
assert orsm.enter_research_mode is qops.enter_research_mode
import quant_swarm.core.ops.run_context as orc
assert orc.RunContext is qops.RunContext and orc.RunSummary is qops.RunSummary
import quant_swarm.core.ops.run_lifecycle as orl
assert orl.RunCheckpoint is qops.RunCheckpoint and orl.RunPhase is qops.RunPhase
import quant_swarm.core.ops.cost_benefit_feedback as ocf
assert ocf.decide is qops.decide and ocf.CostBenefitFeedback is qops.CostBenefitFeedback
import quant_swarm.core.ops as oo
assert oo.RunContext is qops.RunContext
# core.llm 反向 import runmode（旧路径 shim）仍解析到 qops 真相源
import quant_swarm.core.llm as llm
assert llm.RunMode is qops.RunMode, "core.llm 的 runmode 未解析到 qops 真相源"
# G5 判据 1：STUB 世界成本 Unavailable（假输出不计真机账）
from qpanel import Unavailable
class _EL:
    def append(self, *a, **kw): return None
    def query(self, *a, **kw): return []
ctx = qops.RunContext(qops.RuntimeMode(mode=qops.RunMode.STUB), _EL())
stub_cost = ctx.cost()
assert isinstance(stub_cost, Unavailable), "STUB 成本未标为 Unavailable"
# G5 判据 2：REAL 声明缺 stub_backend 由 mode 一致性守卫拒（显式，不静默降级）
try:
    qops.assert_mode_consistent(
        qops.RuntimeMode(mode=qops.RunMode.REAL), has_stub_backend=True)
except qops.ModeViolationError:
    pass
else:
    raise AssertionError("REAL 声明混入 stub_backend 未被拒")
# G5 判据 3：无 stub_backend 的 STUB 声明被拒（禁止静默打真机）
try:
    qops.assert_mode_consistent(
        qops.RuntimeMode(mode=qops.RunMode.STUB), has_stub_backend=False)
except qops.ModeViolationError:
    pass
else:
    raise AssertionError("STUB 声明缺 stub_backend 未被拒")
print("QOPS_OK")
"""


def test_shim_identity_and_g5_criteria():
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", _SNIPPET, str(_SRC)],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, (
        f"qops 判据子进程失败 (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "QOPS_OK" in proc.stdout

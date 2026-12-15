"""G3 目标拓扑守卫（Q89/Q90）：qverdict 裁判包的物理边界与 shim 同一性。

设计稿 §3.2：qverdict 职责 = 独立裁判（进程隔离）/ 裁判血统 / 漂移 / lineage，
证据进、判定出，不产分数、不可被进化。依赖 qledger，不依赖上层 q* 包。

锁死不变量：
1. qverdict 是真相源：6 实现模块物理存在且非空壳；
2. qverdict 零上层 q* import（负向对照：合成上层 import 必被抓到）；
3. 运行时零 quant_swarm.core import（核心防线：core/__init__ 急切 re-export
   judge_lineage 会回踩正在初始化的本包——实测 ImportError，用 TYPE_CHECKING
   断开后无运行时反向依赖）；
4. 旧路径 7 shim 与真相源对象同一（子进程隔离，两种冷启动顺序都验证）；
5. G3 判据：裁判判定类型无分数字段、跨裁判段比较拒绝（含负向对照）。
"""
from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]  # .../src
_QVERDICT = _SRC / "qverdict"

_EXPECTED = {
    "__init__.py", "referee_isolate.py", "referee_panel.py", "judge_lineage.py",
    "drift/__init__.py", "drift/sentinel.py",
    "lineage/__init__.py", "lineage/lineage_graph.py",
}
_UPPER_Q = ("qops", "qorchestrator", "qkernel", "qagents")


def _imports_of(path: Path) -> list[str]:
    out: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(("." * node.level) + node.module)
    return out


def test_qverdict_is_real_source():
    names = {str(p.relative_to(_QVERDICT)).replace("\\", "/")
             for p in _QVERDICT.rglob("*.py")}
    assert _EXPECTED <= names, f"qverdict 缺实现模块: {_EXPECTED - names}"
    assert "class RefereeVerdict" in (_QVERDICT / "referee_isolate.py").read_text(encoding="utf-8")
    assert "class JudgeLineage" in (_QVERDICT / "judge_lineage.py").read_text(encoding="utf-8")


def test_qverdict_never_imports_upper_q_or_core_at_runtime():
    """qverdict 运行时不得 import 上层 q* 包，也不得 import quant_swarm.core.*。

    TYPE_CHECKING 块内的 core.config 是注解用途、运行时不存在，允许。
    Q90 G3 收尾唯一例外：`invariant/registry.py` 函数内取 core.config 的
    INVARIANT_CORE 冻结常量（缺省 core 时），避免 qverdict.import 时环。
    """
    _TRANSITIONAL_CORE = {
        "invariant/registry.py": {"quant_swarm.core.config"},
    }
    offenders: dict[str, list[str]] = {}
    for p in _QVERDICT.rglob("*.py"):
        rel = str(p.relative_to(_QVERDICT)).replace("\\", "/")
        tree = ast.parse(p.read_text(encoding="utf-8"))
        # 收集所有 TYPE_CHECKING 块内的 import 行号（豁免）
        tc_lines: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.If):
                is_tc = (
                    isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING"
                ) or (
                    isinstance(node.test, ast.Attribute)
                    and node.test.attr == "TYPE_CHECKING"
                )
                if is_tc:
                    for sub in ast.walk(node):
                        if isinstance(sub, (ast.Import, ast.ImportFrom)):
                            tc_lines.add(sub.lineno)
        bad: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)) and node.lineno not in tc_lines:
                mods = ([a.name for a in node.names] if isinstance(node, ast.Import)
                        else [node.module or ""])
                for m in mods:
                    if any(m == q or m.startswith(q + ".") for q in _UPPER_Q):
                        bad.append(m)
                    if (m == "quant_swarm.core" or m.startswith("quant_swarm.core.")) \
                            and m not in _TRANSITIONAL_CORE.get(rel, set()):
                        bad.append(m)
        if bad:
            offenders[rel] = bad
    assert not offenders, f"qverdict 越界依赖（运行时）: {offenders}"


def test_detector_catches_synthetic_bad_imports(tmp_path: Path):
    bad = tmp_path / "synthetic.py"
    bad.write_text(
        "from qorchestrator import Orchestrator\n"
        "from quant_swarm.core.config import FrozenThresholds\n",
        encoding="utf-8",
    )
    mods = _imports_of(bad)
    assert any(m.startswith("qorchestrator") for m in mods)
    assert any(m.startswith("quant_swarm.core") for m in mods), (
        "负向对照失效：检测器漏掉反向 import")


_SNIPPET = r"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))  # src 根
order = sys.argv[2] if len(sys.argv) > 2 else "verdict"
if order == "core":
    import quant_swarm.core
import qverdict
for name in qverdict.__all__:
    getattr(qverdict, name)
# 7 个旧路径 shim 对象同一
import quant_swarm.core.judge_lineage as ojl
assert ojl.JudgeLineage is qverdict.JudgeLineage
import quant_swarm.core.invariant.referee_isolate as ori
assert ori.RefereeVerdict is qverdict.RefereeVerdict and ori.IsolatedReferee is qverdict.IsolatedReferee
import quant_swarm.core.invariant.referee_panel as orp
assert orp.InvariantRefereePanel is qverdict.InvariantRefereePanel
import quant_swarm.core.drift as od
assert od.DriftSentinel is qverdict.DriftSentinel
import quant_swarm.core.drift.sentinel as ods
assert ods.DriftSentinel is qverdict.DriftSentinel
import quant_swarm.core.lineage as ol
assert ol.LineageGraph is qverdict.LineageGraph
import quant_swarm.core.lineage.lineage_graph as olg
assert olg.LineageGraph is qverdict.LineageGraph
import quant_swarm.core as core
assert core.JudgeLineage is qverdict.JudgeLineage
# G3 判据 1：判定类型结构层无分数字段
fields = set(qverdict.RefereeVerdict.__dataclass_fields__)
assert not ({"score", "value", "sharpe"} & fields), f"裁判判定含分数字段: {fields}"
# G3 判据 2：跨裁判段比较拒绝
from qverdict import JudgeScorePoint, assert_same_judge_segment, CrossJudgeSegmentError
a = JudgeScorePoint(seq=1, judge_anchor="v1", score=0.9)
b = JudgeScorePoint(seq=2, judge_anchor="v2", score=0.8)
try:
    assert_same_judge_segment(a, b)
except CrossJudgeSegmentError:
    pass
else:
    raise AssertionError("跨裁判段比较未拒绝")
# 负向对照：同段放行（证明判据非恒真）
assert_same_judge_segment(a, JudgeScorePoint(seq=3, judge_anchor="v1", score=0.7))
print("QVERDICT_OK")
"""


def test_shim_identity_and_g3_criteria_both_cold_orders():
    """两种冷启动顺序（qverdict 优先 / core 优先）都验证。"""
    import subprocess
    import sys

    for order in ("verdict", "core"):
        proc = subprocess.run(
            [sys.executable, "-c", _SNIPPET, str(_SRC), order],
            capture_output=True, text=True, timeout=60,
        )
        assert proc.returncode == 0, (
            f"qverdict 判据子进程失败 (order={order}, rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
        assert "QVERDICT_OK" in proc.stdout

"""G0 目标拓扑守卫（Q89）：qledger 事实源地基包的物理边界与 shim 同一性。

设计稿 §3.2：qledger 职责含 content_hash；§3.6 G0 判据「重复 Effect 硬失败 /
无锚点分数拒收 / 删投影可从事件全量重建」。G0a 先落 hash + experiment_anchor
两个纯函数地基（G0b 将迁入 event_log + effect + trial_counter）。

锁死不变量：
1. qledger 是真相源：hash/anchor 模块物理存在且非空壳；
2. qledger 零 quant_swarm import（地基包，依赖方向最底层）；
3. 旧路径 shim（core.invariant.hash / core.experiment_anchor）与真相源对象同一；
4. G0 行为判据仍成立：锚点缺字段拒收、跨锚点比较抛错（子进程隔离，避开包属性覆盖）；
5. 负向对照：合成反向 import 必被抓到（防恒真）。
"""
from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]  # .../src
_QLEDGER = _SRC / "qledger"


def _imports_quant_swarm(path: Path) -> list[str]:
    out: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names if a.name.startswith("quant_swarm")]
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith("quant_swarm"):
                out.append(node.module)
    return out


def test_qledger_is_real_source():
    assert (_QLEDGER / "hash.py").is_file(), "qledger 缺 hash.py"
    assert (_QLEDGER / "experiment_anchor.py").is_file(), "qledger 缺 experiment_anchor.py"
    hash_src = (_QLEDGER / "hash.py").read_text(encoding="utf-8")
    assert "sha256" in hash_src, "qledger.hash 不含实现（疑似空壳）"
    anchor_src = (_QLEDGER / "experiment_anchor.py").read_text(encoding="utf-8")
    assert "class ExperimentAnchor" in anchor_src, "qledger.experiment_anchor 不含实现"


def test_qledger_has_zero_quant_swarm_import():
    offenders = {
        p.name: mods
        for p in _QLEDGER.glob("*.py")
        if (mods := _imports_quant_swarm(p))
    }
    assert not offenders, f"qledger 反向依赖 quant_swarm: {offenders}"


def test_detector_catches_synthetic_reverse_import(tmp_path: Path):
    bad = tmp_path / "synthetic.py"
    bad.write_text("from quant_swarm.core.events import ALL_EVENTS\n", encoding="utf-8")
    assert _imports_quant_swarm(bad), "负向对照失效：检测器漏掉反向 import"


_IDENTITY_SNIPPET = r"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))  # src 根
import qledger
import quant_swarm.core.invariant.hash as hs
import quant_swarm.core.experiment_anchor as an
# 对象同一
for name in ("canonicalize", "canonical_json", "compute_hash", "compute_hash_with_prefix"):
    assert getattr(hs, name) is getattr(qledger, name), f"hash shim.{name} 不同一"
for name in ("ExperimentAnchor", "AnchorFieldMissing", "CrossAnchorComparisonError",
             "REQUIRED_ANCHOR_FIELDS", "AnchoredScore", "assert_same_anchor", "compare_scores"):
    assert getattr(an, name) is getattr(qledger, name), f"anchor shim.{name} 不同一"
# G0 行为判据：锚点缺字段拒收
try:
    qledger.ExperimentAnchor()
except TypeError:
    pass
else:
    raise AssertionError("锚点缺字段未拒收（G0 判据失效）")
# 跨锚点比较抛错
a = qledger.AnchoredScore(experiment_id="a", producer="x", value=0.9)
b = qledger.AnchoredScore(experiment_id="b", producer="x", value=0.8)
try:
    qledger.compare_scores(a, b)
except qledger.CrossAnchorComparisonError:
    pass
else:
    raise AssertionError("跨锚点比较未抛错（G0 判据失效）")
print("QLEDGER_OK")
"""


def test_shim_identity_and_g0_criteria():
    """旧路径 shim 同一 + G0 锚点判据（子进程隔离）。"""
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", _IDENTITY_SNIPPET, str(_SRC)],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, (
        f"qledger 判据子进程失败 (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "QLEDGER_OK" in proc.stdout

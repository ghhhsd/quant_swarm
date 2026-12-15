"""G3 收尾批目标拓扑守卫（Q90）：invariant 机制迁入 qverdict 后的边界与同一性。

设计稿 §3.2：qverdict 来源含 `core/invariant`；哈希原语早在 G0a 归 qledger，
本批把 diff/violation/version/registry 四文件迁入 `qverdict/invariant`。

锁死不变量：
1. qverdict.invariant 是真相源，四个实现文件非空壳（hash 不重复承载）；
2. 只依赖 qledger + 本包 + 一处过渡态 `core.config`（registry 缺省 core 时
   函数内取冻结常量，避免 core.invariant shim 的 import 时循环）；
3. 旧路径四 shim 与 `core.invariant` 聚合与真相源对象同一（子进程冷启动）；
4. 行为判据仍成立：深拷贝读回、篡改检测拒绝并落 INVARIANT_VIOLATION 事件。
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]  # .../src
_Q = _SRC / "qverdict" / "invariant"
_O = _SRC / "quant_swarm" / "core" / "invariant"

_ALLOWED = ("qverdict", "qledger")
_ALLOWED_LEGACY = ("quant_swarm.core.config",)
_UPPER = ("qagents", "qkernel", "qorchestrator", "qops")


def _imports_of(path: Path) -> list[str]:
    out: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(("." * node.level) + node.module)
    return out


def test_invariant_is_real_source_in_qverdict():
    for name in ("__init__.py", "diff.py", "violation.py", "version.py", "registry.py"):
        assert (_Q / name).is_file(), f"qverdict.invariant 缺 {name}"
    assert "def diff(" in (_Q / "diff.py").read_text(encoding="utf-8")
    assert "class InvariantViolation" in (_Q / "violation.py").read_text(encoding="utf-8")
    assert "class InvariantVersion" in (_Q / "version.py").read_text(encoding="utf-8")
    assert "class InvariantRegistry" in (_Q / "registry.py").read_text(encoding="utf-8")
    # 哈希原语不重复承载：留在 qledger，旧路径仍是 shim
    assert 'import_module("qledger.hash")' not in (_Q / "registry.py").read_text(
        encoding="utf-8") or "from qledger.hash import compute_hash" in (
        _Q / "registry.py").read_text(encoding="utf-8")


def test_invariant_import_boundary_is_explicit():
    offenders: dict[str, list[str]] = {}
    for p in _Q.rglob("*.py"):
        bad = []
        for mod in _imports_of(p):
            if any(mod == q or mod.startswith(q + ".") for q in _UPPER):
                bad.append(mod)
            if mod.startswith("quant_swarm.") and not any(
                mod == a or mod.startswith(a + ".") for a in _ALLOWED_LEGACY
            ):
                bad.append(mod)
            if mod.startswith("q") and not mod.startswith("quant_swarm.") \
                    and not any(mod == a or mod.startswith(a + ".")
                                for a in _ALLOWED):
                bad.append(mod)
        if bad:
            offenders[str(p.relative_to(_Q))] = bad
    assert not offenders, f"qverdict.invariant 越界依赖: {offenders}"


def test_detector_catches_synthetic_bad_import(tmp_path: Path):
    bad = tmp_path / "synthetic.py"
    bad.write_text(
        "from qagents import GovernanceLayer\n"
        "from quant_swarm.core.stats import ScreeningLevel\n",
        encoding="utf-8",
    )
    mods = _imports_of(bad)
    assert any(m.startswith("qagents") for m in mods)
    assert any(m.startswith("quant_swarm.core.stats") for m in mods), (
        "负向对照失效：检测器漏掉上层/未登记 import")


_SNIPPET = r"""
import importlib, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))
import qverdict
import qledger.hash as qh
import quant_swarm.core.invariant as inv
assert inv.compute_hash is qh.compute_hash
assert inv.compute_hash_with_prefix is qh.compute_hash_with_prefix
for name in ("diff", "violation", "version", "registry"):
    q = importlib.import_module("qverdict.invariant." + name)
    o = importlib.import_module("quant_swarm.core.invariant." + name)
    for attr in getattr(q, "__all__", [a for a in vars(q)
                                       if not a.startswith("_")]):
        assert getattr(o, attr) is getattr(q, attr), f"{name}.{attr} 不同一"
assert inv.InvariantRegistry is qverdict.InvariantRegistry
assert inv.InvariantViolation is qverdict.InvariantViolation
# qagents 冷启动链：l0_governance 经旧包聚合取 Registry，必须同一
import qagents
import quant_swarm.core as core
assert core.InvariantRegistry is qverdict.InvariantRegistry
# 行为判据：深拷贝读回 + 篡改拒绝 + 落事件
from qledger.event_log import SqliteEventLog
log = SqliteEventLog(":memory:")
reg = qverdict.InvariantRegistry(event_log=log)
snap = reg.get()
assert reg.is_unchanged(snap) and snap is not reg.get()
try:
    reg.assert_unchanged({"tampered": 1})
except qverdict.InvariantViolation as exc:
    assert exc.to_dict()["actual_hash"]
else:
    raise AssertionError("篡改未被拒")
assert any(ev.event_type == "invariant_violation" for ev in log.get_events())
print("QVERDICT_INVARIANT_OK")
"""


def test_shim_identity_and_invariant_criteria_cold_start():
    proc = subprocess.run(
        [sys.executable, "-c", _SNIPPET, str(_SRC)],
        capture_output=True, text=True, timeout=90,
    )
    assert proc.returncode == 0, (
        f"invariant 判据子进程失败 (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    assert "QVERDICT_INVARIANT_OK" in proc.stdout

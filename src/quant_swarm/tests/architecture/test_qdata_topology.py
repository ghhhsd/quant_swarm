"""G1c 目标拓扑守卫（Q89）：qdata 为数据接入侧真相源，quant_ingest 为兼容 shim。

设计稿 greenfield_refactor_design.md §3.2：`qdata ← quant_ingest + ETL 脚本`。
Q89 起 qdata 为真相源，旧 quant_ingest 保留 shim。锁死五条不变量：
1. qdata 是真相源：26 实现模块物理存在且非空壳；
2. qdata 物理零 quant_swarm import（中立包独立性，依赖方向不倒挂）；
3. qdata 依赖 qpanel（目标拓扑 qdata → qpanel，且不再引用旧 quant_panel）；
4. shim / 生产链对象同一（子进程隔离，避开 Python 包顶层属性覆盖）；
5. 负向对照：合成 quant_swarm 反向 import 必被抓到（防恒真）。
"""
from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]  # .../src
_QDATA = _SRC / "qdata"


def _imports(path: Path) -> list[str]:
    out: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(node.module)
    return out


def test_qdata_is_real_source_with_all_modules():
    names = {p.stem for p in _QDATA.glob("*.py")}
    assert "ingest" in names and "fused_panel" in names and "events" in names, (
        f"qdata 缺关键实现模块: {names}"
    )
    assert len(names) >= 25, f"qdata 实现模块数异常（疑似空 shim）: {len(names)}"
    # 真相源非空壳：source.py 应含真实类定义
    assert "class " in (_QDATA / "source.py").read_text(encoding="utf-8")


def test_qdata_has_zero_quant_swarm_import():
    offenders = {
        p.name: [m for m in _imports(p) if m.startswith("quant_swarm")]
        for p in _QDATA.glob("*.py")
    }
    offenders = {k: v for k, v in offenders.items() if v}
    assert not offenders, f"qdata 反向依赖 quant_swarm: {offenders}"


def test_qdata_depends_on_qpanel_not_legacy_quant_panel():
    """目标拓扑 qdata → qpanel；内部不得再引用旧 quant_panel 路径。"""
    legacy = [p.name for p in _QDATA.glob("*.py")
              if any(m.startswith("quant_panel") for m in _imports(p))]
    assert not legacy, f"qdata 仍引用旧 quant_panel: {legacy}"
    # 至少若干模块确实依赖 qpanel 真相源
    qpanel_users = [p.name for p in _QDATA.glob("*.py")
                    if any(m.startswith("qpanel") for m in _imports(p))]
    assert len(qpanel_users) >= 5, f"qdata 未接 qpanel 真相源: {qpanel_users}"


def test_detector_catches_synthetic_reverse_import(tmp_path: Path):
    bad = tmp_path / "synthetic.py"
    bad.write_text("from quant_swarm.core.events import ALL_EVENTS\n", encoding="utf-8")
    assert any(m.startswith("quant_swarm") for m in _imports(bad)), (
        "负向对照失效：检测器漏掉反向 import"
    )


_IDENTITY_SNIPPET = r"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))  # src 根
import qdata
import quant_ingest
assert qdata.__all__, "qdata 顶层 __all__ 为空"
for name in qdata.__all__:
    assert getattr(quant_ingest, name) is getattr(qdata, name), (
        f"shim.{name} 与 qdata.{name} 不是同一对象")
# 事件名真相源：shim 暴露的 events 模块与 qdata.events 同一
import quant_ingest.events as se
import qdata.events as qe
assert se.DATA_LOADED is qe.DATA_LOADED, "事件名真相源未解析到 qdata"
# 生产链：shim 子模块转发的符号与 qdata 真相源同一（模块对象本就不同，符号才需同一）
import quant_ingest.fused_panel as fp
import qdata.fused_panel as qfp
assert fp.load_fused_panel is qfp.load_fused_panel, "fused_panel 符号未解析到 qdata"
print("IDENTITY_OK")
"""


def _run_identity_snippet() -> str:
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", _IDENTITY_SNIPPET, str(_SRC)],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, (
        f"shim 同一性子进程失败 (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return proc.stdout


def test_shim_and_event_source_identical():
    """quant_ingest shim + 事件真相源与 qdata 同一（零行为变更）。"""
    assert "IDENTITY_OK" in _run_identity_snippet()

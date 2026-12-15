"""G1b 目标拓扑守卫（Q89）：qpanel 为中立契约包真相源，quant_panel 为兼容 shim。

设计稿 greenfield_refactor_design.md §3.2：`qpanel ← quant_panel（零依赖）原样搬`。
Q89 起 qpanel 为真相源，旧 quant_panel 保留为转发 shim。锁死四条不变量：
1. qpanel 是真相源：9 个实现模块物理存在且非空壳；
2. qpanel 物理零 quant_swarm import（中立包独立性，依赖方向不倒挂）；
3. shim 与生产链对象同一（子进程隔离，避开 Python 包顶层属性覆盖语义）；
4. 负向对照：合成反向 import 必被检测器抓到（防恒真）。
"""
from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]  # .../src
_QPANEL = _SRC / "qpanel"

_IMPL_MODULES = {
    "__init__", "errors", "contract", "artifact", "caliber_view",
    "panel", "tristate", "reader", "guard", "research_mode",
}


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


def test_qpanel_is_real_source_with_all_modules():
    names = {p.stem for p in _QPANEL.glob("*.py")}
    assert _IMPL_MODULES <= names, f"qpanel 缺实现模块: {_IMPL_MODULES - names}"
    # 真相源非空壳：contract.py 应含真实 dataclass 定义
    contract = (_QPANEL / "contract.py").read_text(encoding="utf-8")
    assert "@dataclass" in contract, "qpanel.contract 不含实现（疑似空 shim）"


def test_qpanel_has_zero_quant_swarm_import():
    offenders = {
        p.name: mods
        for p in _QPANEL.glob("*.py")
        if (mods := _imports_quant_swarm(p))
    }
    assert not offenders, f"qpanel 反向依赖 quant_swarm: {offenders}"


def test_detector_catches_synthetic_reverse_import(tmp_path: Path):
    bad = tmp_path / "synthetic.py"
    bad.write_text("from quant_swarm.core.events import ALL_EVENTS\n", encoding="utf-8")
    assert _imports_quant_swarm(bad), "负向对照失效：检测器漏掉反向 import"


_IDENTITY_SNIPPET = r"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))  # src 根
import qpanel
import quant_panel
assert qpanel.__all__, "qpanel 顶层 __all__ 为空"
for name in qpanel.__all__:
    assert getattr(quant_panel, name) is getattr(qpanel, name), (
        f"shim.{name} 与 qpanel.{name} 不是同一对象")
# 生产链：core/backtest 与 run_identity 从 shim 拿到的对象仍是 qpanel 真相源
import quant_swarm.core.backtest.panel as bp
assert bp.Panel is qpanel.Panel, "core.backtest.panel.Panel 未解析到 qpanel 真相源"
import quant_swarm.core.run_identity as ri
assert ri.ResearchMode is qpanel.ResearchMode, "run_identity.ResearchMode 未解析到 qpanel"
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


def test_shim_and_production_chain_identical():
    """quant_panel shim + 生产链导出的对象与 qpanel 真相源同一（零行为变更）。"""
    assert "IDENTITY_OK" in _run_identity_snippet()

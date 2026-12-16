"""G1b 目标拓扑守卫（Q89/Q98）：qpanel 为中立契约包唯一真相源。

设计稿 greenfield_refactor_design.md §3.2：`qpanel ← qpanel（零依赖）原样搬`。
Q89 起 qpanel 为真相源；Q98 物理删除纯转发的 quant_panel shim。
锁死三条不变量：
1. qpanel 是真相源：9 个实现模块物理存在且非空壳；
2. qpanel 物理零 quant_swarm import（中立包独立性，依赖方向不倒挂）；
3. 负向对照：合成反向 import 必被检测器抓到（防恒真）。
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


# Q98：quant_panel shim 已物理删除，原 "shim 与真相源对象同一" 测试失去
# 被测对象（替换后退化为 `x is x` 恒真式），随 shim 一并移除。

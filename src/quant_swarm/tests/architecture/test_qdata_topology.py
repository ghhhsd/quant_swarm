"""G1c 目标拓扑守卫（Q89/Q98）：qdata 为数据接入侧唯一真相源。

设计稿 greenfield_refactor_design.md §3.2：`qdata ← qdata + ETL 脚本`。
Q89 起 qdata 为真相源；Q98 物理删除纯转发的 quant_ingest shim，
不再保留任何兼容层。锁死三条不变量：
1. qdata 是真相源：26 实现模块物理存在且非空壳；
2. qdata 物理零 quant_swarm import（中立包独立性，依赖方向不倒挂）；
3. qdata 依赖 qpanel（目标拓扑 qdata → qpanel，且不再引用旧 quant_panel）；
负向对照：合成 quant_swarm 反向 import 必被抓到（防恒真）。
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


# Q98：quant_ingest shim 已物理删除，原 "shim 与真相源对象同一" 测试失去
# 被测对象（替换后退化为 `x is x` 恒真式），随 shim 一并移除。

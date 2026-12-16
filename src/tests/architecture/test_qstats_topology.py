"""G1a 目标拓扑守卫（Q89/Q98）：qstats 为统计纯函数唯一真相源。

设计稿 greenfield_refactor_design.md §3.2 目标拓扑里 `qstats` 是独立纯函数包
（零 quant_swarm import）。Q89 起 qstats 为真相源；Q98 物理删除纯转发的
quant_stats shim。本守卫锁死两条不变量：
1. qstats 是真相源：8 个实现模块物理存在，且零 quant_swarm import；
2. 负向对照：AST 检测器对合成反向 import 必须报错（防止断言恒真）。
"""
from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2]  # .../src/quant_swarm/tests/architecture -> .../src
_QSTATS = _SRC / "qstats"

_IMPL_MODULES = {
    "__init__", "result", "deflated_sharpe", "pvalue", "bh_fdr",
    "newey_west", "pbo", "denoise",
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


def test_qstats_is_real_source_with_all_modules():
    """真相源 qstats 物理存在，且含全部 8 个实现模块（非空 shim）。"""
    names = {p.stem for p in _QSTATS.glob("*.py")}
    assert _IMPL_MODULES <= names, f"qstats 缺实现模块: {_IMPL_MODULES - names}"
    # 真相源实现文件应显著大于纯 shim（拒绝把 qstats 也做成转发空壳）
    result = (_QSTATS / "result.py").read_text(encoding="utf-8")
    assert "@dataclass" in result, "qstats.result 不含实现（疑似空 shim）"


def test_qstats_has_zero_quant_swarm_import():
    """物理依赖方向：qstats 不得反向 import quant_swarm。"""
    offenders = {
        p.name: mods
        for p in _QSTATS.glob("*.py")
        if (mods := _imports_quant_swarm(p))
    }
    assert not offenders, f"qstats 反向依赖 quant_swarm: {offenders}"


def test_detector_catches_synthetic_reverse_import(tmp_path: Path):
    """负向对照：合成的 qstats -> quant_swarm import 必须被检测器抓到。"""
    bad = tmp_path / "synthetic.py"
    bad.write_text("from quant_swarm.core.events import ALL_EVENTS\n", encoding="utf-8")
    assert _imports_quant_swarm(bad), "负向对照失效：检测器漏掉反向 import（主断言可能恒真）"


# Q98：quant_stats shim 已物理删除，原 "shim 与真相源对象同一" 测试失去
# 被测对象（替换后退化为 `x is x` 恒真式），随 shim 一并移除。

"""G1a 目标拓扑守卫（Q89）：qstats 为统计纯函数真相源，quant_stats 为兼容 shim。

设计稿 greenfield_refactor_design.md §3.2 目标拓扑里 `qstats` 是独立纯函数包
（零 quant_swarm import）。Q89 起 qstats 为真相源，旧 quant_stats 保留为转发
shim。本守卫锁死三条不变量：
1. qstats 是真相源：8 个实现模块物理存在，且零 quant_swarm import；
2. shim 同一性：quant_stats.<name> is qstats.<name>（非副本，零行为漂移）；
3. core/stats shim 最终也解析到 qstats 对象（整条链同一真相源）。
负向对照：AST 检测器对合成反向 import 必须报错（防止断言恒真）。
"""
from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]  # .../src/quant_swarm/tests/architecture -> .../src
_QSTATS = _SRC / "qstats"
_SHIM = _SRC / "quant_stats"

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


# 同一性验证放在子进程：importlib.import_module("quant_stats.X") 会触发 Python
# 包语义把 quant_stats 包顶层同名属性替换为子模块，污染同进程其它测试
# （test_quant_stats_independence.py::test_shim_reexports_identical_objects）。
# 子进程隔离既验证契约，又零副作用。
_IDENTITY_SNIPPET = r"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1])))  # src 根
import qstats
import quant_stats
assert qstats.__all__, "qstats 顶层 __all__ 为空"
for name in qstats.__all__:
    assert getattr(quant_stats, name) is getattr(qstats, name), (
        f"shim.{name} 与 qstats.{name} 不是同一对象")
import quant_swarm.core.stats as core_stats
for name in ("deflated_sharpe", "bh_fdr", "compute_pbo", "DSRResult"):
    assert getattr(core_stats, name) is getattr(qstats, name), (
        f"core.stats.{name} 未解析到 qstats 真相源")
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


def test_shim_and_source_are_identical_objects():
    """旧 quant_stats shim + core/stats shim 与 qstats 真相源同一（零行为变更）。"""
    assert "IDENTITY_OK" in _run_identity_snippet()


def test_core_stats_chain_resolves_to_qstats():
    """core/stats → quant_stats → qstats 整条链同一真相源（子进程隔离验证）。"""
    assert "IDENTITY_OK" in _run_identity_snippet()

"""quant_stats 独立发包防漂移测试（v2 §7 阶段 2）。

核心不变量：
1. quant_stats 零 quant_swarm 依赖——子进程屏蔽 quant_swarm 后仍可
   import + 运行全部纯函数（真正的「可独立发包」判据，而非文档口号）。
2. core/stats shim 与 quant_stats 是**同一函数/类对象**（零行为漂移）。
3. 独立打包清单存在且不含 quant-swarm 依赖（wheel 可脱离主项目构建）。

负向对照：block quant_swarm 的 finder 本身必须有效（否则测试 1 是假阳性）。
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

# src/ 根目录：editable install 下 quant_stats / quant_swarm 都从这里导入
_SRC = Path(__file__).resolve().parents[3]  # .../src/quant_swarm/tests/core -> .../src
_QUANT_STATS = _SRC / "quant_stats"


def _quant_stats_module_files() -> list[Path]:
    return sorted(_QUANT_STATS.glob("*.py"))


# ---------------------------------------------------------------------------
# 1. AST 静态：quant_stats 不得反向 import quant_swarm
# ---------------------------------------------------------------------------
def test_quant_stats_has_no_quant_swarm_import():
    offenders: list[str] = []
    for path in _quant_stats_module_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("quant_swarm"):
                        offenders.append(f"{path.name}:import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith("quant_swarm"):
                    offenders.append(f"{path.name}:from {node.module}")
    assert not offenders, f"quant_stats 反向依赖 quant_swarm，独立发包失效: {offenders}"


def test_quant_stats_modules_exist():
    names = {p.stem for p in _quant_stats_module_files()}
    expected = {
        "__init__", "result", "deflated_sharpe", "pvalue", "bh_fdr",
        "newey_west", "pbo", "denoise",
    }
    assert expected <= names, f"quant_stats 缺模块: {expected - names}"


# ---------------------------------------------------------------------------
# 2. 子进程隔离：屏蔽 quant_swarm 后 quant_stats 仍可 import + 运行
# ---------------------------------------------------------------------------
_BLOCKER_SNIPPET = r"""
import sys

class _BlockQuantSwarm:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "quant_swarm" or fullname.startswith("quant_swarm."):
            raise ImportError("BLOCKED: " + fullname)
        return None

sys.meta_path.insert(0, _BlockQuantSwarm())

# 负向对照：确认 blocker 真的能挡住 quant_swarm（否则下面是假阳性）
try:
    import quant_swarm  # noqa
except ImportError as e:
    assert "BLOCKED" in str(e), f"blocker 未生效: {e}"
else:
    raise AssertionError("blocker 失效：quant_swarm 仍可导入")

# 隔离环境下导入 quant_stats 全模块 + 跑一个真实纯函数
from quant_stats import (
    bh_fdr, compute_pbo, deflated_sharpe, denoise_covariance,
    newey_west_t_test, sharpe_to_pvalue,
)
r = bh_fdr([0.01, 0.04, 0.3], alpha=0.10)
assert r.n_tests == 3
assert 0.0 <= sharpe_to_pvalue(1.5, 100) <= 1.0
print("ISOLATED_OK")
"""


def test_quant_stats_runs_without_quant_swarm():
    """真正的独立发包判据：屏蔽主项目后统计纯函数仍能运行。"""
    proc = subprocess.run(
        [sys.executable, "-c", _BLOCKER_SNIPPET],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, (
        f"隔离环境失败 (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "ISOLATED_OK" in proc.stdout


# ---------------------------------------------------------------------------
# 3. shim 等价：core/stats 与 quant_stats 是同一对象（零行为漂移）
# ---------------------------------------------------------------------------
def test_shim_reexports_identical_objects():
    import quant_stats
    import quant_swarm.core.stats as shim

    # shim 顶层 __all__ 与 quant_stats 顶层 __all__ 的交集必须对象同一。
    # 差集是主项目特有（SearchBatchCounter/PostHocAssessment 等非纯函数），
    # 以及 quant_stats 新增但 shim 顶层未转发的 newey_west_t_test（模块级
    # shim 已转发），均不属于本次「转发同一性」的断言范围。
    shared = set(quant_stats.__all__) & set(shim.__all__)
    assert {
        "deflated_sharpe", "bh_fdr", "compute_pbo",
        "denoise_covariance", "sharpe_to_pvalue", "DSRResult",
    } <= shared, f"关键纯函数未同时出现在 shim 与 quant_stats 顶层: {shared}"
    for name in shared:
        assert getattr(shim, name) is getattr(quant_stats, name), (
            f"shim.{name} 与 quant_stats.{name} 不是同一对象"
        )


def test_shim_module_reexports_identical_function():
    from quant_stats.bh_fdr import bh_fdr as core_bh_fdr
    from quant_swarm.core.stats.bh_fdr import bh_fdr as shim_bh_fdr

    assert shim_bh_fdr is core_bh_fdr


# ---------------------------------------------------------------------------
# 4. 打包清单完整性（可独立构建 wheel，不含 quant-swarm 依赖）
# ---------------------------------------------------------------------------
def test_standalone_packaging_manifest():
    pyproject = _QUANT_STATS / "pyproject.toml"
    assert pyproject.exists(), "quant_stats 缺独立 pyproject.toml，无法单独发包"
    text = pyproject.read_text(encoding="utf-8")
    assert 'name = "quant-stats"' in text
    assert "quant-swarm" not in text.lower(), "独立包不得依赖 quant-swarm"
    assert "numpy" in text and "scipy" in text
    assert (_QUANT_STATS / "README.md").exists(), "独立包缺 README.md"


def test_top_level_api_importable():
    import quant_stats

    for name in quant_stats.__all__:
        assert hasattr(quant_stats, name), f"顶层 API 缺 {name}"

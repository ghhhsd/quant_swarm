"""Q91 组合根收编拓扑守卫：脚本 shim → qops.composition_root 真相源。

设计稿 §3.2 qops 行「组合根从脚本回收到包内属后续独立议题」的落地判据。
strangler 口径：脚本只做 sys.path 引导 + 显式 re-export，装配行为全在包内；
两种冷启动顺序下公开函数对象同一，CLI 仍可独立执行。

锁死不变量：
1. 真相源非空壳、脚本确为薄 shim（负向对照：脚本不得再含装配行为）；
2. 入口确实装配 qledger/qops/qagents/qorchestrator 四层与中立数据侧；
3. 合成违规 import 能被检测器抓到（证明第 2 项不是恒真）；
4. 两种冷启动顺序下 shim 同一 + `python scripts/run_agent_cycle.py --help` 可用。
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3]
_ROOT = _SRC.parent
_TRUTH = _SRC / "qops" / "composition_root.py"
_ENTRY = _ROOT / "scripts" / "run_agent_cycle.py"


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out.update(a.name for a in n.names)
        elif isinstance(n, ast.ImportFrom) and n.module:
            out.add(("." * n.level) + n.module)
    return out


def test_composition_root_is_truth_and_script_is_thin_shim():
    src = _TRUTH.read_text(encoding="utf-8")
    assert "def main(" in src and "run_single_round(" in src
    assert "assert_mode_consistent(mode, panel)" in src
    shim = _ENTRY.read_text(encoding="utf-8")
    assert "from qops.composition_root import" in shim
    assert "def main(" not in shim
    assert "create_event_log(" not in shim
    assert "Orchestrator(" not in shim


def test_composition_root_wires_all_q_layers():
    mods = _imports(_TRUTH)
    for pkg in ("qledger", "qops", "qagents", "qorchestrator",
                "quant_panel", "quant_ingest"):
        assert any(m == pkg or m.startswith(pkg + ".") for m in mods), (
            f"组合根未装配 {pkg}: {sorted(mods)}")
    # LLM 基础设施真相源已迁 qllm（G6-1）。
    assert any(m == "qllm" or m.startswith("qllm.") for m in mods)


def test_detector_catches_synthetic_upper_import(tmp_path: Path):
    bad = tmp_path / "synthetic_ops_module.py"
    bad.write_text("from qorchestrator.orchestrator import Orchestrator\n",
                   encoding="utf-8")
    mods = _imports(bad)
    assert any(m.startswith("qorchestrator") for m in mods), (
        "负向对照失效：检测器漏掉非入口模块的上层 q* import")


_COLD = r"""
import importlib.util, sys
sys.path.insert(0, sys.argv[1])
if sys.argv[2] == 'shim_first':
    spec = importlib.util.spec_from_file_location('entry_shim', sys.argv[3])
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    truth = importlib.import_module('qops.composition_root')
else:
    truth = importlib.import_module('qops.composition_root')
    spec = importlib.util.spec_from_file_location('entry_shim', sys.argv[3])
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
for name in ('_build_panel', '_load_env', 'build_experiment_anchor',
             'build_llm', 'main'):
    assert getattr(shim, name) is getattr(truth, name), name
print('COMPOSITION_ROOT_SHIM_OK')
"""


def test_cold_start_both_orders_and_cli_shim_work():
    import importlib  # 子进程脚本内使用，这里仅保持模块面清晰

    for order in ("shim_first", "truth_first"):
        proc = subprocess.run(
            [sys.executable, "-c", _COLD, str(_SRC), order, str(_ENTRY)],
            capture_output=True, text=True, timeout=60,
        )
        assert proc.returncode == 0, (
            f"{order} 冷启动失败:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        assert "COMPOSITION_ROOT_SHIM_OK" in proc.stdout

    cli = subprocess.run(
        [sys.executable, str(_ENTRY), "--help"],
        capture_output=True, text=True, cwd=str(_ROOT), timeout=60,
    )
    assert cli.returncode == 0, cli.stderr
    assert "--replay-mode" in cli.stdout

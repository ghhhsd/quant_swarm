"""G6-1：qllm 必须成为 LLM 基础设施的真相源。"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3] / "qllm"


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


def test_qllm_truth_source_is_non_empty():
    assert (_SRC / "audited_client.py").exists()
    import qllm

    assert callable(qllm.create_llm_client)
    assert qllm.AuditedLLMClient.__module__ == "qllm.audited_client"


def test_qllm_has_no_quant_swarm_imports():
    for path in _SRC.glob("*.py"):
        bad = [m for m in _imported_modules(path)
               if m == "quant_swarm" or m.startswith("quant_swarm.")]
        assert not bad, f"{path.name} 仍依赖旧包: {bad}"


def test_legacy_llm_path_is_gone_and_qllm_is_truth():
    """Q98：旧 shim 已物理删除，qllm 是唯一真相源。"""
    truth = importlib.import_module("qllm")
    assert truth.create_llm_client is not None
    assert truth.AuditedLLMClient is not None

    truth_parser = importlib.import_module("qllm.defensive_parser")
    assert truth_parser.DefensiveParser is not None

    # 旧路径不再可导入（零 re-export 的证明）
    try:
        importlib.import_module("quant_swarm.core.llm")
    except ModuleNotFoundError:
        pass
    else:
        raise AssertionError("旧 quant_swarm.core.llm shim 仍可导入")


def test_detector_catches_synthetic_legacy_import(tmp_path: Path):
    probe = tmp_path / "probe.py"
    probe.write_text("from quant_swarm.core.llm import create_llm_client\n",
                     encoding="utf-8")
    bad = [m for m in _imported_modules(probe)
           if m == "quant_swarm" or m.startswith("quant_swarm.")]
    assert bad, "负向对照失效：检测器漏掉旧包 import"

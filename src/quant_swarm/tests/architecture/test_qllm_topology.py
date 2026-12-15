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


def test_legacy_llm_path_resolves_to_qllm():
    legacy = importlib.import_module("quant_swarm.core.llm")
    truth = importlib.import_module("qllm")
    assert legacy.create_llm_client is truth.create_llm_client
    assert legacy.AuditedLLMClient is truth.AuditedLLMClient

    legacy_parser = importlib.import_module(
        "quant_swarm.core.llm.defensive_parser")
    truth_parser = importlib.import_module("qllm.defensive_parser")
    assert legacy_parser.DefensiveParser is truth_parser.DefensiveParser


def test_detector_catches_synthetic_legacy_import(tmp_path: Path):
    probe = tmp_path / "probe.py"
    probe.write_text("from quant_swarm.core.llm import create_llm_client\n",
                     encoding="utf-8")
    bad = [m for m in _imported_modules(probe)
           if m == "quant_swarm" or m.startswith("quant_swarm.")]
    assert bad, "负向对照失效：检测器漏掉旧包 import"

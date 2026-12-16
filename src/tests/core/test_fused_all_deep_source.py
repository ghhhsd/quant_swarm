"""fused_all 深度源选择守卫（Q118）：统一估值源优先，缺失时回退旧表。"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "build_fused_all.py"


def _module():
    spec = importlib.util.spec_from_file_location("_build_fused_all", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _layout(base: Path):
    return SimpleNamespace(source_parquet_dir=lambda sid: base / sid)


def test_resolve_valuation_prefers_unified_source(tmp_path):
    mod = _module()
    base = tmp_path / "parquet"
    (base / "valuation_full").mkdir(parents=True)
    (base / "ftshare_valuation_all").mkdir(parents=True)

    assert mod.resolve_valuation_dir(_layout(base)).name == "valuation_full"


def test_resolve_valuation_falls_back_when_unified_missing(tmp_path):
    mod = _module()
    base = tmp_path / "parquet"
    (base / "ftshare_valuation_all").mkdir(parents=True)

    assert mod.resolve_valuation_dir(_layout(base)).name == "ftshare_valuation_all"

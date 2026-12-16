"""valuation_full 统一估值源的 AKShare 分片加载守卫（Q118）。

负向对照覆盖：分片含 asset 列（应只从文件名取）、空目录、脏日期不误判。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import polars as pl
import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "build_valuation_full.py"


def _module():
    spec = importlib.util.spec_from_file_location("_build_valuation_full", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _write_part(path: Path, dates: list[str]) -> None:
    pl.DataFrame({
        "date": dates,
        "pe_ttm": [10.0] * len(dates),
        "market_cap": [1e9] * len(dates),
    }).write_parquet(path)


def test_load_ak_valuation_extracts_asset_and_casts_date(tmp_path):
    mod = _module()
    _write_part(tmp_path / "asset=000001.SZ.parquet",
                ["1991-01-13", "2020-01-02"])
    _write_part(tmp_path / "asset=600519.SH.parquet", ["2020-01-02"])

    got = mod.load_ak_valuation(tmp_path)

    assert got.columns == ["date", "asset", "pe_ratio_ak", "market_cap_ak"]
    assert got["date"].dtype == pl.Date
    assert set(got["asset"].to_list()) == {"000001.SZ", "600519.SH"}
    assert got.height == 3
    assert got.filter(pl.col("date") == pl.date(1991, 1, 13)).height == 1


def test_load_ak_valuation_rejects_part_with_embedded_asset(tmp_path):
    mod = _module()
    pl.DataFrame({
        "date": ["2020-01-02"], "asset": ["000001.SZ"],
        "pe_ttm": [10.0], "market_cap": [1e9],
    }).write_parquet(tmp_path / "asset=000001.SZ.parquet")

    with pytest.raises(ValueError, match="不应含 asset 列"):
        mod.load_ak_valuation(tmp_path)


def test_load_ak_valuation_rejects_empty_dir(tmp_path):
    mod = _module()
    with pytest.raises(ValueError, match="无 asset"):
        mod.load_ak_valuation(tmp_path)


def test_load_ak_valuation_bad_date_becomes_null_not_crash(tmp_path):
    mod = _module()
    pl.DataFrame({
        "date": ["not-a-date"], "pe_ttm": [None], "market_cap": [1.0],
    }).write_parquet(tmp_path / "asset=000002.SZ.parquet")

    got = mod.load_ak_valuation(tmp_path)

    assert got.filter(pl.col("date").is_null()).height == 1
    assert got.filter(pl.col("asset") == "000002.SZ").height == 1

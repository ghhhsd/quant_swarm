"""flow_full 合并的 date 归一化守卫（Q121）。

痛点：NeoData 分片用 `YYYYMMDD`，FTShare 用 `YYYY-MM-DD`，
混存会让 `unique(subset=["asset","date"])` 把同一天当成两个键，
从而使「重叠日 FTShare 优先」失效。本测试覆盖归一化与负向对照。
"""
from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

import polars as pl
import pytest

# 脚本在仓库根 scripts/，不在 src 包路径里；按文件路径加载。
_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "fetch_neodata_flow.py"
_spec = importlib.util.spec_from_file_location("fetch_neodata_flow", _SCRIPT)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _nd(asset: str, date: str, main: float) -> pl.DataFrame:
    return pl.DataFrame({
        "asset": [asset], "date": [date], "main_net_inflow": [main],
        "retail_net_inflow": [1.0], "super_large_net_inflow": [2.0],
        "large_net_inflow": [3.0], "source": ["neodata"],
    })


def _ft(asset: str, date: str, main: float) -> pl.DataFrame:
    # FTShare 原始只有 4 列（date 为 YYYY-MM-DD）
    return pl.DataFrame({"asset": [asset], "date": [date], "main_net_inflow": [main]})


def test_normalize_compact_date_to_canonical():
    out = mod.normalize_flow_date(pl.DataFrame({"date": ["20190731", "20231229"]}))
    assert out["date"].to_list() == ["2019-07-31", "2023-12-29"]


def test_normalize_is_idempotent_on_canonical_date():
    """已是 YYYY-MM-DD 的不再变化（避免重复加连字符）。"""
    out = mod.normalize_flow_date(pl.DataFrame({"date": ["2024-01-02"]}))
    assert out["date"].to_list() == ["2024-01-02"]


def test_normalize_accepts_polars_date_dtype():
    out = mod.normalize_flow_date(
        pl.DataFrame({"date": [date(2024, 1, 2)]}, schema={"date": pl.Date})
    )
    assert out["date"].to_list() == ["2024-01-02"]


def test_merge_keeps_ftshare_on_same_day_despite_format_mismatch():
    """核心回归：跨格式同日必须视为同一键，且 FTShare 值胜出。"""
    merged = mod.merge_flow_frames(
        _nd("600000.SH", "20231229", 111.0),
        _ft("600000.SH", "2023-12-29", 222.0),
    )
    assert merged.height == 1
    row = merged.row(0, named=True)
    assert row["date"] == "2023-12-29"
    assert row["main_net_inflow"] == 222.0  # FTShare 优先
    assert row["source"] == "ftshare"


def test_merge_negative_control_without_normalization_would_duplicate():
    """负向对照：未归一化时同日两种格式是两条独立键（旧行为）。"""
    raw = pl.concat([
        _nd("600000.SH", "20231229", 111.0),
        _ft("600000.SH", "2023-12-29", 222.0).with_columns(
            pl.lit("ftshare").alias("source"),
            pl.lit(None, dtype=pl.Float64).alias("retail_net_inflow"),
            pl.lit(None, dtype=pl.Float64).alias("super_large_net_inflow"),
            pl.lit(None, dtype=pl.Float64).alias("large_net_inflow"),
        ).select(mod.MERGE_COLS),
    ])
    # 证明混存格式下 unique 不去重 → 这正是要修的隐患
    assert raw.unique(subset=["asset", "date"], keep="last").height == 2


def test_merge_preserves_distinct_days():
    merged = mod.merge_flow_frames(
        _nd("600000.SH", "20231228", 111.0),
        _ft("600000.SH", "2024-01-02", 222.0),
    )
    assert merged.height == 2
    assert sorted(merged["date"].to_list()) == ["2023-12-28", "2024-01-02"]


def test_merge_all_empty_raises():
    with pytest.raises(ValueError):
        mod.merge_flow_frames(None, None)

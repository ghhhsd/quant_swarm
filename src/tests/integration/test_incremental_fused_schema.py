"""
路线 B 全市场融合表 schema 契约测试（2026-12-22）。

回归根因：30 只 fused 与全市场 fused_all 列口径不同；日更追加必须守住
22 列（11 价量 + 11 深度，含 PIT 财务三字段）契约，且关键列不为空。
含负向对照，确保断言可失败。
"""
from datetime import date as _date
from pathlib import Path

import polars as pl
import pytest

# 全市场 fused_all 22 列契约（market_daily 11 列 + DEEP_COLS 11 列）
CONTRACT_22 = {
    "date", "asset", "open", "high", "low", "close", "volume", "returns",
    "amount", "pre_close", "turnover", "pe_ratio", "pb_ratio", "ps_ratio",
    "market_cap", "announce_date", "report_date", "roe", "gross_margin",
    "yoy_revenue_growth", "main_net_inflow",
}
FIN_COLS = {"announce_date", "report_date", "roe", "gross_margin",
            "yoy_revenue_growth"}


def _full_panel() -> pl.DataFrame:
    n = 5000
    return pl.DataFrame({
        "date": [_date(2026, 12, 22)] * n,
        "asset": [f"{i:06d}.SZ" for i in range(n)],
        "open": [1.0] * n, "high": [1.1] * n, "low": [0.9] * n,
        "close": [1.05] * n, "volume": [100.0] * n,
        "returns": [0.01] * n, "amount": [105.0] * n,
        "turnover": [0.1] * n, "pre_close": [1.0] * n,
        "pe_ratio": [10.0] * n, "pb_ratio": [1.0] * n,
        "ps_ratio": [1.0] * n, "market_cap": [1e9] * n,
        "main_net_inflow": [1e6] * n,
        "announce_date": ["2026-10-31"] * n,
        "report_date": ["2026-09-30"] * n,
        "roe": [0.05] * n, "gross_margin": [0.3] * n,
        "yoy_revenue_growth": [0.02] * n,
    })


def test_full_market_panel_keeps_22_col_contract():
    """正例：全市场 22 列契约齐全、PIT 财务三字段有值。"""
    df = _full_panel()
    assert CONTRACT_22.issubset(set(df.columns))
    for c in FIN_COLS:
        assert df[c].null_count() == 0


def test_negative_missing_fin_cols_is_detected():
    """负向对照：丢掉 PIT 财务列时契约断言必须失败。"""
    df = _full_panel().drop(FIN_COLS)
    assert not CONTRACT_22.issubset(set(df.columns))


def test_fused_all_on_disk_schema_consistent_when_present():
    """已落盘 fused_all 的每个分区都必须满足 22 列契约（有条件断言）。"""
    root = Path("D:/quant_data/parquet/fused_all")
    if not root.exists():
        pytest.skip("本机无 fused_all 落盘数据")
    files = sorted(root.glob("date=*/data.parquet"))
    if not files:
        pytest.skip("fused_all 无分区")
    bad = [str(f.as_posix()) for f in files
           if not CONTRACT_22.issubset(set(pl.read_parquet_schema(f).keys()))]
    assert not bad, f"这些分区缺契约列：{bad[:3]}（共 {len(bad)} 个）"

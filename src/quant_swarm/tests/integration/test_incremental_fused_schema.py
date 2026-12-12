"""
增量融合 schema 契约测试（v6.4 续，2026-12-01）。

回归根因：fetch_incremental.py 传无 schema 的空财报表，
MultiSourceAligner 按 aux_df.columns 决定 join 列 → 5 个财报列整列丢失，
追加进 fused 后与主表 schema 不一致（load_parquet ColumnNotFound）。

这些是**可失败断言**：schema 一旦退化立即红，含负向对照确认断言有效。
"""
import sys
from datetime import date as _date
from pathlib import Path

import polars as pl
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from quant_swarm.core.data.aligner import MultiSourceAligner  # noqa: E402

# 21 列契约（与 core/data/contract.py、scripts/unify_fused_hfq.py 一致）
CONTRACT_21 = {
    "date", "asset", "open", "high", "low", "close", "volume", "returns",
    "amount", "pre_close", "turnover", "pe_ratio", "pb_ratio", "ps_ratio",
    "market_cap", "announce_date", "report_date", "roe", "gross_margin",
    "yoy_revenue_growth", "main_net_inflow",
}
FUND_COLS = {"announce_date", "report_date", "roe", "gross_margin",
             "yoy_revenue_growth"}


def _base_df() -> pl.DataFrame:
    return pl.DataFrame({
        "date": [_date(2026, 12, 2)] * 2,
        "asset": ["600519.SH", "000001.SZ"],
        "open": [1.0, 2.0], "high": [1.1, 2.1], "low": [0.9, 1.9],
        "close": [1.05, 2.05], "volume": [100.0, 200.0],
        "returns": [0.01, 0.02], "amount": [105.0, 410.0],
        "turnover": [0.1, 0.2], "pre_close": [1.0, 2.0],
        "pe_ratio": [10.0, 20.0], "pb_ratio": [1.0, 2.0],
        "ps_ratio": [1.0, 2.0], "market_cap": [1e9, 2e9],
        "main_net_inflow": [1e6, 2e6],
    })


def test_empty_fundamental_keeps_full_contract(tmp_event_log, ):
    """带 schema 的空财报表 → 21 列一行不少（可失败断言）。"""
    from fetch_incremental import _empty_fundamental

    aligned = MultiSourceAligner(event_log=tmp_event_log).align(_base_df(), {
        "baostock_valuation": pl.DataFrame(),
        "ftshare_valuation": pl.DataFrame(),
        "baostock_fundamental_pit": _empty_fundamental(),
        "ftshare_capital_flow": pl.DataFrame(),
    }).df

    assert FUND_COLS.issubset(set(aligned.columns)), (
        f"财报列丢失：{FUND_COLS - set(aligned.columns)}"
    )
    assert CONTRACT_21.issubset(set(aligned.columns)), (
        f"契约列不全：{CONTRACT_21 - set(aligned.columns)}"
    )
    # 稀疏不 ffill：空财报列必须全 null，不能编造值
    for c in FUND_COLS:
        assert aligned[c].null_count() == aligned.height, f"{c} 应全空"


def test_negative_plain_empty_df_drops_fund_cols(tmp_event_log, ):
    """负向对照：无 schema 的空表确实会丢 5 个财报列（证明断言有效）。"""
    aligned = MultiSourceAligner(event_log=tmp_event_log).align(_base_df(), {
        "baostock_fundamental_pit": pl.DataFrame(),
    }).df

    assert not FUND_COLS.intersection(set(aligned.columns)), (
        "无 schema 空表应丢财报列；若未丢，说明断言失去区分力"
    )


def test_fused_partitions_schema_consistent_when_present():
    """已落盘 fused 的每个分区都必须满足 21 列契约（有条件断言）。"""
    layout_root = Path("D:/quant_data/parquet/fused")
    if not layout_root.exists():
        pytest.skip("本机无 fused 落盘数据")
    files = sorted(layout_root.glob("date=*/data.parquet"))
    if not files:
        pytest.skip("fused 无分区")
    bad = [str(f.as_posix()) for f in files
           if not CONTRACT_21.issubset(set(pl.read_parquet_schema(f).keys()))]
    assert not bad, f"这些分区缺契约列：{bad[:3]}（共 {len(bad)} 个）"

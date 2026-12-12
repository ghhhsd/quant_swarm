"""v5.4 多源数据接入测试：FundamentalDataSource PIT + MultiSourceAligner。

覆盖：
1. FundamentalDataSource 按 announce_date（披露日）PIT 过滤，消除前视偏差
2. MultiSourceAligner 以价量基准表为基准，低频表 left join 保持稀疏 NaN
"""
import datetime as dt

import polars as pl
import pytest

from quant_swarm.core.data import (
    FundamentalDataSource, MultiSourceAligner,
    generate_synthetic_data,
)


# =============================================================================
# 1. FundamentalDataSource：announce_date PIT
# =============================================================================

def _make_fund_df():
    """构造一个含报告期(date)与披露日(announce_date)分离的财报表。"""
    return pl.DataFrame({
        "date": [
            dt.date(2024, 9, 30),   # 报告期 Q3
            dt.date(2024, 9, 30),
            dt.date(2024, 12, 31),  # 报告期 Q4
        ],
        "asset": ["A001", "A002", "A001"],
        "announce_date": [
            dt.date(2024, 10, 28),  # Q3 财报 10-28 才披露
            dt.date(2024, 11, 15),
            dt.date(2025, 1, 20),   # Q4 财报 次年 1-20 披露
        ],
        "roe": [0.15, 0.12, 0.18],
        "gross_margin": [0.40, 0.35, 0.42],
    })


def test_fundamental_pit_excludes_future_disclosure(tmp_event_log, ):
    """PIT：as_of 早于披露日时，该财报不可见（消除前视）。"""
    src = FundamentalDataSource.from_dataframe(_make_fund_df(), event_log=tmp_event_log)
    loaded = src.load(as_of="2024-11-01")
    # 只剩 announce_date <= 2024-11-01 的 1 条（A001 的 10-28）
    assert loaded.height == 1
    assert loaded["asset"].to_list() == ["A001"]
    assert loaded["roe"].to_list() == [0.15]


def test_fundamental_pit_includes_past_disclosure(tmp_event_log, ):
    """PIT：as_of 晚于披露日时，财报可见。"""
    src = FundamentalDataSource.from_dataframe(_make_fund_df(), event_log=tmp_event_log)
    loaded = src.load(as_of="2025-02-01")
    # 全部 3 条都已披露
    assert loaded.height == 3


def test_fundamental_pit_no_as_of_returns_all(tmp_event_log, ):
    """无 as_of 时返回全部（不做 PIT 截断）。"""
    src = FundamentalDataSource.from_dataframe(_make_fund_df(), event_log=tmp_event_log)
    loaded = src.load()
    assert loaded.height == 3


def test_fundamental_pit_uses_announce_not_report_date(tmp_event_log, ):
    """关键断言：PIT 用 announce_date，不是报告期 date。

    若错误地按 date（报告期）过滤，Q3 财报（date=2024-09-30）会在
    9-30 就"可见"，但实际 10-28 才披露——这是前视偏差。
    验证 as_of=2024-10-01（早于 10-28 披露日）时 Q3 财报不可见。
    """
    src = FundamentalDataSource.from_dataframe(_make_fund_df(), event_log=tmp_event_log)
    loaded = src.load(as_of="2024-10-01")
    # 所有财报披露日都 >= 10-28，10-01 时无一可见
    assert loaded.height == 0


def test_fundamental_source_id(tmp_event_log, ):
    src = FundamentalDataSource.from_dataframe(
        _make_fund_df(), source_id_str="fundamental_test",
        event_log=tmp_event_log,
    )
    assert src.source_id() == "fundamental_test"


# =============================================================================
# 2. MultiSourceAligner：多源 join
# =============================================================================

def test_aligner_base_grid_complete(tmp_event_log, ):
    """基准表标准化后 (date, asset) 网格完整。"""
    base = generate_synthetic_data(120, 10, seed=1)
    result = MultiSourceAligner(event_log=tmp_event_log).align(base)
    assert result.n_rows == 120 * 10
    assert result.n_dates == 120
    assert result.n_assets == 10


def test_aligner_low_freq_field_stays_sparse(tmp_event_log, ):
    """低频字段 join 后保持稀疏 NaN，不被 ffill 填满。"""
    base = generate_synthetic_data(120, 10, seed=1)
    dates = base["date"].unique().sort().to_list()
    assets = base["asset"].unique().sort().to_list()

    # 资金流只覆盖 1 只资产（模拟稀疏）
    flow_df = pl.DataFrame({
        "date": dates,
        "asset": [assets[0]] * len(dates),
        "northbound_net_flow": [1e6 + i for i in range(len(dates))],
    })
    result = MultiSourceAligner(event_log=tmp_event_log).align(base, {"capital_flow": flow_df})
    # 基准 1200 行完整，northbound 只有 120 行有值 → 1080 行 NaN
    assert result.n_rows == 1200
    assert result.nan_counts["northbound_net_flow"] == 1080
    assert result.aux_fields["capital_flow"] == 1


def test_aligner_preserves_base_fields(tmp_event_log, ):
    """join 不覆盖/丢失基准表已有字段。"""
    base = generate_synthetic_data(120, 10, seed=2)
    result = MultiSourceAligner(event_log=tmp_event_log).align(base)
    for col in ("returns", "close", "volume", "turnover", "pe_ratio"):
        assert col in result.df.columns


def test_aligner_multiple_aux_sources(tmp_event_log, ):
    """多张低频表可同时 join。"""
    base = generate_synthetic_data(120, 10, seed=3)
    dates = base["date"].unique().sort().to_list()
    assets = base["asset"].unique().sort().to_list()

    flow_df = pl.DataFrame({
        "date": dates,
        "asset": [assets[0]] * len(dates),
        "northbound_net_flow": [1.0] * len(dates),
    })
    # 财报只覆盖 2 只资产 × 1 天
    fund_df = pl.DataFrame({
        "date": [dates[0]] * 2,
        "asset": assets[:2],
        "announce_date": [dates[0]] * 2,
        "roe": [0.15, 0.12],
    })
    result = MultiSourceAligner(event_log=tmp_event_log).align(
        base, {"capital_flow": flow_df, "fundamental": fund_df},
    )
    assert result.aux_fields["capital_flow"] == 1
    assert result.aux_fields["fundamental"] >= 2  # announce_date + roe
    assert "northbound_net_flow" in result.df.columns
    assert "roe" in result.df.columns

"""MultiIndex 标准化测试。"""
import datetime as dt
import pytest
import polars as pl
from quant_swarm.core.data import (
    MultiIndexManager, generate_synthetic_data,
)


def test_standardize_basic(tmp_event_log, ):
    """基本标准化。"""
    df = generate_synthetic_data(100, 10, seed=42)
    manager = MultiIndexManager(event_log=tmp_event_log)
    result = manager.standardize(df)
    assert result.n_dates == 100
    assert result.n_assets == 10
    assert result.df.height == 100 * 10


def test_standardize_detects_asset_changes(tmp_event_log, ):
    """检测资产增删。"""
    df1 = generate_synthetic_data(100, 10, seed=42)
    manager = MultiIndexManager(event_log=tmp_event_log)
    manager.standardize(df1)

    # 第二次：资产减少
    df2 = df1.filter(pl.col("asset") != "A009")
    result = manager.standardize(df2)
    assert "A009" in result.removed_assets


def test_standardize_duplicate_raises(tmp_event_log, ):
    """重复 (date, asset) 抛异常。"""
    df = generate_synthetic_data(100, 10, seed=42)
    duplicated = pl.concat([df, df.head(10)])
    manager = MultiIndexManager(event_log=tmp_event_log)
    with pytest.raises(ValueError):
        manager.standardize(duplicated)


def test_standardize_cross_market_detection(tmp_event_log, ):
    """跨市场检测（每个资产的有效日期数不同）。"""
    df = generate_synthetic_data(100, 10, seed=42)
    # 模拟某资产缺 10 天
    df_modified = df.filter(
        ~((pl.col("asset") == "A000") & (pl.col("date") < dt.date(2018, 1, 11)))
    )
    manager = MultiIndexManager(event_log=tmp_event_log)
    result = manager.standardize(df_modified)
    assert result.is_cross_market
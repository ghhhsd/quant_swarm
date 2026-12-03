"""Dtype 强制测试。"""
import datetime as dt
import pytest
import polars as pl
from quant_swarm.core.data import (
    DTypeValidator, DTypeCheckResult, EXPECTED_DTYPES,
)


def test_dtype_valid():
    """合法 dtype。"""
    df = pl.DataFrame({
        "date": [dt.date(2018, 1, 1)],
        "asset": ["A001"],
        "returns": [0.01],
        "close": [100.0],
        "volume": [1000.0],
        "turnover": [0.01],
        "pe_ratio": [15.0],
        "market_cap": [1e9],
    })
    validator = DTypeValidator()
    result = validator.validate(df.schema)
    assert result.ok


def test_dtype_float32_rejected():
    """float32 被拒。"""
    df = pl.DataFrame({
        "returns": [0.01],
    }).with_columns(pl.col("returns").cast(pl.Float32))
    validator = DTypeValidator()
    result = validator.validate(df.schema)
    assert not result.ok
    assert result.field == "returns"
    assert "Float64" in result.reason or "Float64" in result.expected


def test_date_tz_naive():
    """date 必须 tz-naive。"""
    df = pl.DataFrame({
        "date": [dt.datetime(2018, 1, 1, tzinfo=dt.timezone.utc)],
    })
    validator = DTypeValidator()
    result = validator.validate_date_tz_naive(df)
    assert not result.ok
    assert "tz-naive" in result.reason


def test_null_sentinel_rejected():
    """-999 哨兵值被拒。"""
    df = pl.DataFrame({
        "returns": [0.01, -999.0, 0.02],
    })
    validator = DTypeValidator()
    result = validator.validate_null_consistency(df)
    assert not result.ok
    assert "-999" in result.reason


def test_null_empty_string_rejected():
    """空串被拒。"""
    df = pl.DataFrame({
        "industry": ["tech", "", "finance"],
    })
    validator = DTypeValidator()
    result = validator.validate_null_consistency(df)
    assert not result.ok
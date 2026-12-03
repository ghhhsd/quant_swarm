"""股票池/行业/股息数据源测试（v6.23 M2/M3/M4，fetcher 注入，无网络依赖）。"""
import numpy as np
import pytest
import polars as pl

from quant_swarm.core.data.universe_source import (
    UniverseDataSource, IndustryDataSource, DividendDataSource,
    _safe_float, filter_universe,
)


def test_universe_source_basic():
    """股票基本资料：上市日/退市日/ST 状态解析。"""
    def basic_fetcher(bs_code):
        if bs_code == "sh.600519":
            return {"code": bs_code, "ipoDate": "2001-08-27",
                    "outDate": "", "status": "1", "code_name": "贵州茅台"}
        if bs_code == "sz.000001":
            return {"code": bs_code, "ipoDate": "1991-04-03",
                    "outDate": "", "status": "1", "code_name": "平安银行"}
        # 已退市股
        return {"code": bs_code, "ipoDate": "2000-01-01",
                "outDate": "2020-06-30", "status": "0", "code_name": "退市股"}

    src = UniverseDataSource(basic_fetcher=basic_fetcher, auto_login=False)
    df = src.load_universe(["600519", "000001", "000002"])

    assert df.height == 3
    # 茅台：在上市，无退市日
    moutai = df.filter(df["asset"] == "600519.SH").row(0)
    assert moutai[df.columns.index("ipo_date")] == "2001-08-27"
    assert moutai[df.columns.index("delist_date")] is None
    assert moutai[df.columns.index("is_st")] is False
    # 退市股：有退市日
    delisted = df.filter(df["asset"] == "000002.SZ").row(0)
    assert delisted[df.columns.index("delist_date")] == "2020-06-30"
    assert delisted[df.columns.index("status")] == "0"


def test_universe_source_detect_st():
    """ST 检测。"""
    assert UniverseDataSource._detect_st("ST某某") is True
    assert UniverseDataSource._detect_st("*ST某某") is True
    assert UniverseDataSource._detect_st("贵州茅台") is False


def test_industry_source():
    """行业分类：申万一级行业解析。"""
    def industry_fetcher(bs_code):
        return {"sh.600519": "食品饮料", "sz.000001": "银行"}.get(bs_code, "")

    src = IndustryDataSource(industry_fetcher=industry_fetcher,
                             auto_login=False)
    df = src.load_industry(["600519", "000001"])

    assert df.height == 2
    moutai = df.filter(df["asset"] == "600519.SH").row(0)
    assert moutai[df.columns.index("industry")] == "食品饮料"
    bank = df.filter(df["asset"] == "000001.SZ").row(0)
    assert bank[df.columns.index("industry")] == "银行"


def test_dividend_source():
    """股息：每股现金分红解析（PIT 用除权日）。"""
    # 模拟 baostock query_dividend_data 返回结构
    fields = ["code", "dividOperateDate", "dividCashPsBeforeTax"]

    def dividend_fetcher(bs_code, year):
        # 同一年返回两笔分红（测试去重前的原始行数）
        data = {
            2024: [
                ["sh.600519", "2024-06-28", "25.911"],
                ["sh.600519", "2024-12-20", "30.876"],
            ],
        }
        return fields, data.get(year, [])

    src = DividendDataSource(dividend_fetcher=dividend_fetcher,
                             auto_login=False)
    df = src.load_dividend(["600519"], years=2)

    assert df.height == 2
    # 最新一笔分红 30.876
    assert df["cash_div"].max() == 30.876
    # 日期字段存在
    assert "date" in df.columns


def test_dividend_source_skips_zero_cash():
    """零现金分红（送股不送钱）应被跳过。"""
    fields = ["code", "dividOperateDate", "dividCashPsBeforeTax"]

    def dividend_fetcher(bs_code, year):
        data = {
            2024: [
                ["sh.600519", "2024-06-28", "0.0"],
                ["sh.600519", "2024-12-20", "10.0"],
            ],
        }
        return fields, data.get(year, [])

    src = DividendDataSource(dividend_fetcher=dividend_fetcher,
                             auto_login=False)
    df = src.load_dividend(["600519"], years=2)
    # 只有 10.0 那笔保留
    assert df.height == 1
    assert df["cash_div"][0] == 10.0


def test_safe_float():
    """_safe_float 边界处理。"""
    assert _safe_float(["a", "b", "1.5"], 2) == 1.5
    assert _safe_float(["a", "b", ""], 2) is None
    assert _safe_float(["a", "b", "None"], 2) is None
    assert _safe_float(["a"], 5) is None
    assert _safe_float(["a", "b", "abc"], 2) is None


# =============================================================================
# M3 幸存者偏差过滤测试
# =============================================================================

def _make_universe_df():
    """构造 universe 表：A 存活、B 未上市、C 已退市、D 为 ST。"""
    return pl.DataFrame({
        "asset": ["A", "B", "C", "D"],
        "ipo_date": ["2015-01-01", "2020-01-01", "2010-01-01", "2015-01-01"],
        "delist_date": [None, None, "2020-12-31", None],
        "is_st": [False, False, False, True],
        "status": ["1", "1", "0", "1"],
    })


def test_filter_universe_removes_pre_ipo():
    """未上市日（date < ipo_date）应被剔除。"""
    df = pl.DataFrame({
        "date": ["2019-12-31", "2020-01-01", "2020-06-01"],
        "asset": ["B", "B", "B"],
        "close": [10.0, 11.0, 12.0],
    })
    uni = _make_universe_df()
    out = filter_universe(df, uni)
    # B 的 ipo 是 2020-01-01，2019-12-31 那行应被剔除
    assert out.height == 2
    assert "2019-12-31" not in out["date"].to_list()


def test_filter_universe_removes_delisted():
    """已退市日（date > delist_date）应被剔除。"""
    df = pl.DataFrame({
        "date": ["2020-12-30", "2020-12-31", "2021-01-01"],
        "asset": ["C", "C", "C"],
        "close": [10.0, 11.0, 12.0],
    })
    uni = _make_universe_df()
    out = filter_universe(df, uni)
    # C 退市日是 2020-12-31，2021-01-01 那行应被剔除
    assert out.height == 2
    assert "2021-01-01" not in out["date"].to_list()


def test_filter_universe_removes_st():
    """ST 股票应被剔除。"""
    df = pl.DataFrame({
        "date": ["2020-01-01", "2020-01-02"],
        "asset": ["D", "D"],
        "close": [10.0, 11.0],
    })
    uni = _make_universe_df()
    out = filter_universe(df, uni)
    assert out.height == 0


def test_filter_universe_keeps_normal():
    """正常存续股应保留。"""
    df = pl.DataFrame({
        "date": ["2016-01-01", "2020-01-01", "2024-01-01"],
        "asset": ["A", "A", "A"],
        "close": [10.0, 11.0, 12.0],
    })
    uni = _make_universe_df()
    out = filter_universe(df, uni)
    assert out.height == 3  # 全部保留


def test_filter_universe_keeps_unknown_asset():
    """负向对照：universe 里没有的资产不应被误删（保守策略）。"""
    df = pl.DataFrame({
        "date": ["2020-01-01"],
        "asset": ["UNKNOWN"],
        "close": [10.0],
    })
    uni = _make_universe_df()
    out = filter_universe(df, uni)
    assert out.height == 1  # 未知资产保留


def test_filter_universe_empty_universe():
    """空 universe 表应原样返回。"""
    df = pl.DataFrame({
        "date": ["2020-01-01"],
        "asset": ["A"],
        "close": [10.0],
    })
    out = filter_universe(df, pl.DataFrame())
    assert out.height == 1

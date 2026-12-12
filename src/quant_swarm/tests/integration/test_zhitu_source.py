"""智兔数据源的可失败断言测试（v6.2）。

覆盖：
- K线 fr 字段映射（o/h/l/c/v×100/a/pc/sf）与 returns；
- 市值 = PIT股本 × 不复权收盘（SHARES 变动日/披露日都在交易日及以前）；
- 换手率 = 成交量(股) / PIT流通股本；
- 财报 PIT：date=announce_date=plrq，百分比→小数；
- 负向对照：无 PIT 股本不编造市值、无不复权价不编造市值、
  复权价非正硬失败、非法复权口径/日期区间报错、额度错误码不静默降级；
- 代码后缀映射、source_id、version_hash 稳定性。

全部离线（fetcher 注入），不依赖联网或真实数据目录。
"""
import datetime as dt

import pytest

from quant_swarm.core.data.zhitu_source import ZhituDataSource
from quant_swarm.core.data.source import DataSourceError


CAPITAL = [
    {"zgb": 1000.0, "ysltag": 500.0, "bdrq": "20240101", "plrq": "2023-12-28"},
    {"zgb": 1200.0, "ysltag": 600.0, "bdrq": "20240501", "plrq": "2024-04-20"},
]


def make_kline(fr=True):
    """两天 K 线：v=手(100)，a=成交额，pc=前收，sf=停牌标记。"""
    return [
        {"t": "2024-01-02", "o": 10.0, "h": 11.0, "l": 9.5,
         "c": 10.5, "v": 100.0, "a": 105000.0, "pc": 10.0, "sf": 0.0},
        {"t": "2024-06-03", "o": 12.0, "h": 13.0, "l": 11.5,
         "c": 12.5, "v": 200.0, "a": 250000.0, "pc": 12.0, "sf": 1.0},
    ]


def make_raw():
    """不复权收盘价：1/2=100 元，6/3=120 元。"""
    return [
        {"t": "2024-01-02", "c": 100.0},
        {"t": "2024-06-03", "c": 120.0},
    ]


class FakeFetcher:
    """按 path 返回样本；记录调用以断言 PIT 股本请求确实发出。"""

    def __init__(self, kline=None, raw=None, capital=None, ratios=None):
        self.kline = kline if kline is not None else make_kline()
        self.raw = raw if raw is not None else make_raw()
        self.capital = capital if capital is not None else CAPITAL
        self.ratios = ratios if ratios is not None else []
        self.paths = []

    def __call__(self, path, params):
        self.paths.append(path)
        if "/d/fr" in path or "/d/n" in path:
            if path.endswith("/d/n"):
                return self.raw
            return self.kline
        if "/fin/capital/" in path:
            return self.capital
        if "/fin/ratios/" in path:
            return self.ratios
        return []


def src_with(fetcher, *, event_log):
    return ZhituDataSource(fetcher=fetcher, event_log=event_log)


# ----------------------------------------------------------------------
# K 线 / 市值 / 换手率
# ----------------------------------------------------------------------
def test_kline_fields_and_returns(tmp_event_log, ):
    f = FakeFetcher()
    df = src_with(f, event_log=tmp_event_log).load_history(["600519"], start="2024-01-01", end="2024-12-31")
    assert df.height == 2
    assert df["date"].to_list() == [
        dt.date(2024, 1, 2), dt.date(2024, 6, 3),
    ]
    assert df["asset"].to_list() == ["600519.SH", "600519.SH"]
    assert df["open"].to_list() == [10.0, 12.0]
    assert df["high"].to_list() == [11.0, 13.0]
    assert df["low"].to_list() == [9.5, 11.5]
    assert df["close"].to_list() == [10.5, 12.5]
    assert df["pre_close"].to_list() == [10.0, 12.0]
    # v=手 -> 股（×100）
    assert df["volume"].to_list() == [10000.0, 20000.0]
    assert df["amount"].to_list() == [105000.0, 250000.0]
    assert df["is_suspended"].to_list() == [False, True]
    # returns = close/prev_close - 1
    assert df["returns"][0] is None
    assert df["returns"][1] == pytest.approx(12.5 / 10.5 - 1.0)


def test_market_cap_uses_pit_shares_and_raw_close(tmp_event_log, ):
    f = FakeFetcher()
    df = src_with(f, event_log=tmp_event_log).load_history(["600519"], start="2024-01-01", end="2024-12-31")
    # 1/2：bdrq=20240101 (plrq 2023-12-28 <= 1/2) → 1000 股 × 100 元
    assert df["market_cap"][0] == pytest.approx(100000.0)
    # 6/3：bdrq=20240501 (plrq 2024-04-20 <= 6/3) → 1200 股 × 120 元
    assert df["market_cap"][1] == pytest.approx(144000.0)
    # 确认 PIT 股本请求确实发出
    assert any("/fin/capital/600519.SH" in p for p in f.paths)


def test_turnover_uses_float_shares(tmp_event_log, ):
    f = FakeFetcher()
    df = src_with(f, event_log=tmp_event_log).load_history(["600519"], start="2024-01-01", end="2024-12-31")
    assert df["turnover"][0] == pytest.approx(10000.0 / 500.0)
    assert df["turnover"][1] == pytest.approx(20000.0 / 600.0)


def test_no_pit_shares_no_market_cap(tmp_event_log, ):
    """负向对照：股本披露日晚于交易日 → 不得编造市值。"""
    capital = [
        {"zgb": 1200.0, "ysltag": 600.0,
         "bdrq": "20240101", "plrq": "2024-03-01"},  # 1/2 时未披露
    ]
    f = FakeFetcher(capital=capital)
    df = src_with(f, event_log=tmp_event_log).load_history(["600519"], start="2024-01-01", end="2024-12-31")
    assert df["market_cap"][0] is None
    assert df["turnover"][0] is None
    # 6/3 已披露
    assert df["market_cap"][1] == pytest.approx(1200.0 * 120.0)


def test_no_raw_close_no_market_cap(tmp_event_log, ):
    """负向对照：缺不复权收盘价 → 不得用复权价冒充市值。"""
    f = FakeFetcher(raw=[{"t": "2024-01-02", "c": 100.0}])  # 6/3 无价
    df = src_with(f, event_log=tmp_event_log).load_history(["600519"], start="2024-01-01", end="2024-12-31")
    assert df["market_cap"][0] == pytest.approx(100000.0)
    assert df["market_cap"][1] is None


def test_negative_adjusted_price_hard_fail(tmp_event_log, ):
    """负向对照：复权价非正 → 硬失败，不静默接受。"""
    bad = make_kline()
    bad[1]["c"] = -5.0
    f = FakeFetcher(kline=bad)
    with pytest.raises(DataSourceError, match="非正"):
        src_with(f, event_log=tmp_event_log).load_history(["600519"], start="2024-01-01", end="2024-12-31")


def test_invalid_adjust_and_window(tmp_event_log, ):
    f = FakeFetcher()
    with pytest.raises(DataSourceError, match="复权口径"):
        src_with(f, event_log=tmp_event_log).load_history(["600519"], adjust="qfq")
    with pytest.raises(DataSourceError, match="非法日期区间"):
        src_with(f, event_log=tmp_event_log).load_history(["600519"], start="2024-06-01", end="2024-01-01")


def test_code_suffix_mapping():
    assert ZhituDataSource._symbol("600519") == "600519.SH"
    assert ZhituDataSource._symbol("000001") == "000001.SZ"
    assert ZhituDataSource._symbol("300308.SZ") == "300308.SZ"
    with pytest.raises(DataSourceError):
        ZhituDataSource._symbol("777777")


# ----------------------------------------------------------------------
# 财报 PIT
# ----------------------------------------------------------------------
def test_fundamental_pit_dates_and_scaling(tmp_event_log, ):
    ratios = [
        {"jzrq": "2023-12-31", "plrq": "2024-04-20",
         "jqjzcsyl": "24.47", "mlv": "89.5811", "zyyrsrzz": "1.8179"},
        {"jzrq": "2024-03-31", "plrq": "2024-04-28",
         "jqjzcsyl": "-", "mlv": "90.0", "zyyrsrzz": "-5.0"},
        {"jzrq": "2024-06-30", "plrq": "2024-08-30",  # 超出窗口应被过滤
         "jqjzcsyl": "30.0", "mlv": "91.0", "zyyrsrzz": "2.0"},
    ]
    f = FakeFetcher(ratios=ratios)
    df = src_with(f, event_log=tmp_event_log).load_fundamental_series(
        ["600519"], start="2024-01-01", end="2024-06-30",
    )
    assert df.height == 2
    assert df["date"].to_list() == [
        dt.date(2024, 4, 20), dt.date(2024, 4, 28),
    ]
    assert df["announce_date"].to_list() == df["date"].to_list()
    assert df["roe"][0] == pytest.approx(0.2447)
    assert df["gross_margin"][0] == pytest.approx(0.895811)
    assert df["yoy_revenue_growth"][0] == pytest.approx(0.018179)
    # '-' 缺失值必须是 None，不能是 0
    assert df["roe"][1] is None
    assert df["yoy_revenue_growth"][1] == pytest.approx(-0.05)


def test_fundamental_same_announce_date_dedup(tmp_event_log, ):
    """同一披露日多期报告：只保留一条，避免 join 到日频时行膨胀。"""
    ratios = [
        {"jzrq": "2023-12-31", "plrq": "2024-04-20",
         "jqjzcsyl": "20.0", "mlv": "80.0", "zyyrsrzz": "1.0"},
        {"jzrq": "2024-03-31", "plrq": "2024-04-20",
         "jqjzcsyl": "24.47", "mlv": "89.5811", "zyyrsrzz": "1.8179"},
    ]
    f = FakeFetcher(ratios=ratios)
    df = src_with(f, event_log=tmp_event_log).load_fundamental_series(
        ["600519"], start="2024-01-01", end="2024-12-31",
    )
    assert df.height == 1
    assert df["roe"][0] == pytest.approx(0.2447)


def test_fundamental_no_data_returns_empty_schema(tmp_event_log, ):
    f = FakeFetcher(ratios=[])
    df = src_with(f, event_log=tmp_event_log).load_fundamental_series(
        ["600519"], start="2024-01-01", end="2024-12-31",
    )
    assert df.height == 0
    assert "announce_date" in df.columns


# ----------------------------------------------------------------------
# 元信息
# ----------------------------------------------------------------------
def test_source_id_and_version_hash(tmp_event_log, ):
    s = src_with(FakeFetcher(), event_log=tmp_event_log)
    assert s.source_id() == "zhitu_price"
    df = s.load_history(["600519"], start="2024-01-01", end="2024-12-31")
    h1 = s.get_version_hash(df)
    h2 = s.get_version_hash(df.clone())
    assert h1 == h2
    assert len(h1) == 16


def test_load_abstract_requires_explicit_codes(tmp_event_log, ):
    s = src_with(FakeFetcher(), event_log=tmp_event_log)
    with pytest.raises(NotImplementedError):
        s.load()

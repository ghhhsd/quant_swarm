"""
v5.10 历史序列数据源测试（baostock 估值/财报 + 东财资金流）。

覆盖：
- 代码前缀映射（baostock sh./sz.、东财 secid）
- baostock turn 百分比 → 小数（关键坑）
- 日线字段映射（peTTM/pbMRQ/psTTM → 契约字段）
- 财报 pubDate → date + announce_date（PIT 真实披露日）
- 同期 MBRevenue 同比；缺上一年同期 → None
- PIT 负向对照：as_of 早于披露日时财报不可见
- 东财 f52 → main_net_inflow；无效 kline 行跳过
- 缺失必需字段硬报错

全部用 fetcher 替身，不联网（baostock auto_login=False）。
"""
import datetime as dt

import polars as pl
import pytest

from quant_swarm.core.data.baostock_source import (
    BaostockDataSource, _to_bs_code, _to_asset,
)
from quant_swarm.core.data.eastmoney_flow_source import (
    EastmoneyFlowDataSource, _to_secid,
)
from quant_swarm.core.data.source import DataSourceError


# ---------------------------------------------------------------------------
# baostock 日线扩展序列
# ---------------------------------------------------------------------------

def test_baostock_code_mapping():
    assert _to_bs_code("600519") == "sh.600519"
    assert _to_bs_code("000001") == "sz.000001"
    assert _to_bs_code("688825") == "sh.688825"
    assert _to_asset("sh.600519") == "600519.SH"
    assert _to_asset("sz.000001") == "000001.SZ"


def _daily_fetcher(rows):
    fields = list(rows[0].keys()) if rows else []
    def fetch(code, start, end):
        return fields, [[r[f] for f in fields] for r in rows]
    return fetch


def test_daily_turn_percent_to_decimal(tmp_event_log, ):
    """baostock turn=0.3415 (%%) → 契约 turnover=0.003415。"""
    rows = [{
        "date": "2025-01-02", "code": "sh.600519", "preclose": "1400.0",
        "amount": "6192213062.63", "turn": "0.3415",
        "peTTM": "22.2", "pbMRQ": "6.7", "psTTM": "10.4",
        "pcfNcfTTM": "18.0",
    }]
    src = BaostockDataSource(event_log=tmp_event_log, 
        daily_fetcher=_daily_fetcher(rows), auto_login=False,
    )
    df = src.load_history_series(["600519"])
    assert df.height == 1
    assert df["turnover"][0] == pytest.approx(0.003415)
    assert df["pe_ratio"][0] == pytest.approx(22.2)
    assert df["pb_ratio"][0] == pytest.approx(6.7)
    assert df["ps_ratio"][0] == pytest.approx(10.4)
    assert df["amount"][0] == pytest.approx(6192213062.63)
    assert df["pre_close"][0] == pytest.approx(1400.0)
    assert "close" not in df.columns  # 不覆盖基准表价量


def test_daily_missing_turn_field_hard_error(tmp_event_log, ):
    """返回缺 turn 字段 → 抛错，不静默产出 NaN。"""
    fields = ["date", "code", "peTTM"]
    src = BaostockDataSource(event_log=tmp_event_log, 
        daily_fetcher=lambda code, start, end: (fields, [["2025-01-02", "sh.600519", "22"]]),
        auto_login=False,
    )
    with pytest.raises(DataSourceError, match="缺"):
        src.load_history_series(["600519"])


# ---------------------------------------------------------------------------
# baostock 财报序列（pubDate PIT）
# ---------------------------------------------------------------------------

_PROFIT_FIELDS = [
    "code", "pubDate", "statDate", "roeAvg", "npMargin", "gpMargin",
    "netProfit", "epsTTM", "MBRevenue", "totalShare", "liqaShare",
]


def _profit_row(pub, stat, roe, gp, rev):
    return ["sh.600519", pub, stat, roe, "0.5", gp, "1000", "60",
            rev, "1000", "1000"]


def _profit_fetcher(payload):
    """payload: {(code, year, quarter): (fields, rows)}"""
    def fetch(code, year, quarter):
        return payload.get((code, year, quarter), (_PROFIT_FIELDS, []))
    return fetch


def test_fundamental_pubdate_is_pit_date(tmp_event_log, ):
    """date = announce_date = pubDate（真实披露日），不是报告期。"""
    payload = {
        ("600519", 2024, 4): (_PROFIT_FIELDS, [
            _profit_row("2025-04-18", "2024-12-31", "0.34", "0.91", "1000"),
        ]),
        ("600519", 2025, 4): (_PROFIT_FIELDS, [
            _profit_row("2026-04-17", "2025-12-31", "0.36", "0.92", "1100"),
        ]),
    }
    src = BaostockDataSource(event_log=tmp_event_log, 
        profit_fetcher=_profit_fetcher(payload), auto_login=False,
    )
    df = src.load_fundamental_series(["600519"], years=1, end_year=2025)
    assert df.height == 2
    assert df["date"].to_list() == [
        dt.date(2025, 4, 18), dt.date(2026, 4, 17),
    ]
    assert df["announce_date"].to_list() == df["date"].to_list()
    assert df["report_date"].to_list() == [
        dt.date(2024, 12, 31), dt.date(2025, 12, 31),
    ]
    # 同期同比：1100/1000 - 1 = 10%
    assert df["yoy_revenue_growth"][1] == pytest.approx(0.10)
    assert df["yoy_revenue_growth"][0] is None  # 缺 2023 同期，不近似


def test_fundamental_pit_filter_excludes_late_disclosure(tmp_event_log, ):
    """负向对照：as_of 早于 pubDate → 财报不可见（无前视）。"""
    import datetime as dt
    payload = {
        ("600519", 2025, 4): (_PROFIT_FIELDS, [
            _profit_row("2026-04-17", "2025-12-31", "0.36", "0.92", "1100"),
        ]),
    }
    src = BaostockDataSource(event_log=tmp_event_log, 
        profit_fetcher=_profit_fetcher(payload), auto_login=False,
    )
    df = src.load_fundamental_series(["600519"], years=0, end_year=2025)
    assert df.height == 1
    from quant_swarm.core.data.fundamental_source import _filter_by_announce_date
    visible = _filter_by_announce_date(df, "2026-04-16", "announce_date")
    assert visible.height == 0
    visible = _filter_by_announce_date(df, "2026-04-17", "announce_date")
    assert visible.height == 1


# ---------------------------------------------------------------------------
# 东财资金流
# ---------------------------------------------------------------------------

def test_eastmoney_secid_mapping():
    assert _to_secid("600519") == "1.600519"
    assert _to_secid("000001") == "0.000001"
    assert _to_secid("688825.SH") == "1.688825"


def test_eastmoney_f52_is_main_net_inflow(tmp_event_log, ):
    """f52（大单+超大单）是主力净流入；无效行跳过。"""
    klines = [
        "2026-11-27,-99238944.0,-393239.0,99632176.0,-22303072.0,"
        "-76935872.0,-1.70,-0.01,1.70,-0.38,-1.32,1472.36,0.23,0.00,0.00",
        "bad-line",
    ]
    src = EastmoneyFlowDataSource(fetcher=lambda code, limit: klines, event_log=tmp_event_log)
    df = src.load_history(["600519"], years=1)
    assert df.height == 1
    assert df["date"][0] == dt.date(2026, 11, 27)
    assert df["main_net_inflow"][0] == pytest.approx(-99238944.0)
    assert df["asset"][0] == "600519.SH"
    # f62 收盘价 1472.36 不应被误当资金流
    assert 1472.36 not in df["main_net_inflow"].to_list()


# ---------------------------------------------------------------------------
# 多源对齐：全 NaN 基准列允许被真实序列覆盖
# ---------------------------------------------------------------------------

def test_aligner_overwrites_all_null_base_column(tmp_event_log, ):
    """腾讯 turnover 全 NaN → baostock 真实换手率应覆盖。"""
    from quant_swarm.core.data import MultiSourceAligner
    base = pl.DataFrame({
        "date": ["2025-01-02", "2025-01-03"],
        "asset": ["A", "A"],
        "turnover": [None, None],
        "close": [10.0, 11.0],
    })
    aux = pl.DataFrame({
        "date": ["2025-01-02", "2025-01-03"],
        "asset": ["A", "A"],
        "turnover": [0.01, 0.02],
    })
    result = MultiSourceAligner(event_log=tmp_event_log).align(base, {"valuation": aux})
    assert result.df["turnover"].to_list() == [0.01, 0.02]
    assert result.df["close"].to_list() == [10.0, 11.0]


def test_aligner_keeps_base_column_with_real_values(tmp_event_log, ):
    """负向对照：基准表已有真实值 → 不被辅助表冲掉。"""
    from quant_swarm.core.data import MultiSourceAligner
    base = pl.DataFrame({
        "date": ["2025-01-02"], "asset": ["A"], "close": [10.0],
    })
    aux = pl.DataFrame({
        "date": ["2025-01-02"], "asset": ["A"], "close": [999.0],
    })
    result = MultiSourceAligner(event_log=tmp_event_log).align(base, {"bad_source": aux})
    assert result.df["close"].to_list() == [10.0]

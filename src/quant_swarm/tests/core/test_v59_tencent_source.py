"""
v5.9 腾讯历史日线数据源测试。

覆盖：
- O-C-H-L 字段顺序解析（关键坑：不是 OHLC）
- 分段计算 _make_segments（≤700 自然日）
- 成交量单位换算（科创板股 vs 其余手×100）
- qfq 负价断言（等差复权失真）
- 空数据返回空（次新股无覆盖，不误判为风控）
- 分段拼接去重
- returns 由复权 close 日环比算
- 前缀推断（sh/sz）

全部用 mock fetcher，不联网。
"""
import datetime as dt
import polars as pl
import pytest

from quant_swarm.core.data.tencent_source import (
    TencentDataSource, _make_segments, _to_symbol, _to_asset,
)
from quant_swarm.core.data.source import DataSourceError


def _row(date, o, c, h, l, v):
    """腾讯原始行：[date, open, close, high, low, volume]（O,C,H,L 顺序）。"""
    return [date, str(o), str(c), str(h), str(l), str(v)]


def _mock_fetch(rows_by_code):
    """fetcher(code, start, end, adjust) -> rows。"""
    def fetcher(code, start, end, adjust):
        return rows_by_code.get(code, [])
    return fetcher


def _mk_src(rows_by_code, *, event_log, **kwargs):
    return TencentDataSource(event_log=event_log, fetcher=_mock_fetch(rows_by_code), **kwargs)


# ---------------------------------------------------------------------------

def test_ohlc_order_parsing(tmp_event_log, ):
    """关键：腾讯是 O,C,H,L 顺序，不是 OHLC。"""
    rows = [_row("2025-01-02", 10, 12, 15, 9, 1000)]
    src = _mk_src({"600519": rows}, event_log=tmp_event_log)
    df = src.load_history(["600519"], start="2025-01-01", end="2025-01-03")
    assert df.height == 1
    assert df["open"][0] == 10.0
    assert df["close"][0] == 12.0
    assert df["high"][0] == 15.0
    assert df["low"][0] == 9.0


def test_volume_unit_main_board(tmp_event_log, ):
    """主板成交量是手 → ×100 转股。"""
    rows = [_row("2025-01-02", 10, 10, 10, 10, 100)]
    src = _mk_src({"600519": rows}, event_log=tmp_event_log)
    df = src.load_history(["600519"], start="2025-01-01", end="2025-01-03")
    assert df["volume"][0] == 10000.0  # 100 手 × 100


def test_volume_unit_star_market(tmp_event_log, ):
    """科创板成交量已是股 → 不乘 100。"""
    rows = [_row("2025-01-02", 10, 10, 10, 10, 100)]
    src = _mk_src({"688256": rows}, event_log=tmp_event_log)
    df = src.load_history(["688256"], start="2025-01-01", end="2025-01-03")
    assert df["volume"][0] == 100.0


def test_returns_from_adjusted_close(tmp_event_log, ):
    """returns 由复权 close 日环比算（小数）。"""
    rows = [
        _row("2025-01-02", 10, 10, 10, 10, 100),
        _row("2025-01-03", 10, 11, 11, 10, 100),  # +10%
    ]
    src = _mk_src({"600519": rows}, event_log=tmp_event_log)
    df = src.load_history(["600519"], start="2025-01-01", end="2025-01-05")
    assert df.height == 2
    assert df["returns"][0] is None or df["returns"][0] != df["returns"][0]  # NaN
    assert abs(df["returns"][1] - 0.1) < 1e-9


def test_make_segments():
    """6 年切成 ≤700 自然日的段。"""
    segs = _make_segments("2020-01-01", "2026-11-28")
    assert len(segs) == 4
    for s, e in segs:
        d1, d2 = dt.date.fromisoformat(s), dt.date.fromisoformat(e)
        assert (d2 - d1).days < 700
    # 连续性：段之间无缺口
    for i in range(len(segs) - 1):
        next_start = dt.date.fromisoformat(segs[i + 1][0])
        cur_end = dt.date.fromisoformat(segs[i][1])
        assert (next_start - cur_end).days == 1


def test_make_segments_invalid_range():
    with pytest.raises(DataSourceError):
        _make_segments("2026-01-01", "2020-01-01")


def test_qfq_negative_price_assert(tmp_event_log, ):
    """qfq 负价断言：等差复权失真时抛错。"""
    rows = [_row("2025-01-02", -5, -3, -2, -6, 100)]
    src = _mk_src({"600519": rows}, event_log=tmp_event_log)
    with pytest.raises(DataSourceError, match="非正值"):
        src.load_history(["600519"], start="2025-01-01", end="2025-01-03",
                         adjust="qfq")


def test_empty_data_skipped(tmp_event_log, ):
    """空数据（次新股无覆盖）返回空，不误判为风控。"""
    src = _mk_src({"688825": []}, event_log=tmp_event_log)
    df = src.load_history(["688825"], start="2025-01-01", end="2025-01-03")
    assert df.height == 0


def test_segment_dedup(tmp_event_log, ):
    """分段拼接时重叠日期去重。"""
    # mock fetcher 对每段都返回相同日期（模拟边界重叠）
    rows = [_row("2025-01-02", 10, 10, 10, 10, 100)]
    src = _mk_src({"600519": rows}, event_log=tmp_event_log)
    df = src.load_history(["600519"], start="2025-01-01", end="2026-06-01")
    # 多段返回相同日期 → 去重后只剩 1 行
    assert df.height == 1
    assert df["asset"].n_unique() == 1


def test_symbol_and_asset_prefix():
    assert _to_symbol("600519") == "sh600519"
    assert _to_symbol("000001") == "sz000001"
    assert _to_symbol("688256") == "sh688256"
    assert _to_symbol("300750") == "sz300750"
    assert _to_symbol("sh600519") == "sh600519"
    assert _to_asset("600519") == "600519.SH"
    assert _to_asset("000001") == "000001.SZ"
    assert _to_asset("688256") == "688256.SH"


def test_version_hash_stable(tmp_event_log, ):
    rows = [_row("2025-01-02", 10, 10, 10, 10, 100)]
    src = _mk_src({"600519": rows}, event_log=tmp_event_log)
    df = src.load_history(["600519"], start="2025-01-01", end="2025-01-03")
    h1 = src.get_version_hash(df)
    h2 = src.get_version_hash(df)
    assert h1 == h2
    assert len(h1) == 16


def test_turnover_is_nan(tmp_event_log, ):
    """腾讯日线无换手率 → turnover 为 NaN。"""
    rows = [_row("2025-01-02", 10, 10, 10, 10, 100)]
    src = _mk_src({"600519": rows}, event_log=tmp_event_log)
    df = src.load_history(["600519"], start="2025-01-01", end="2025-01-03")
    assert "turnover" in df.columns
    assert df["turnover"][0] is None or df["turnover"][0] != df["turnover"][0]

"""
v6.24 复权因子推导测试。

覆盖：
- 纯分红事件的等比比率与后复权价格
- 送股 / 配股事件
- 非交易日 ex_date → 映射到其后第一个交易日
- 前复权 qfq 与后复权 bqfq 的收益率等价
- volume / amount 不被复权
- 负向对照：P_prev 缺失跳过、ratio 越界跳过、空事件表、缺列填充、非法 method

全部纯函数，不联网。
"""
import datetime as dt

import polars as pl
import pytest

from quant_swarm.core.data.adjust import (
    apply_adjust,
    build_factors,
    event_ratios,
)


def _prices(asset: str, rows: list[tuple[str, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "asset": [asset] * len(rows),
            "date": [dt.date.fromisoformat(d) for d, _ in rows],
            "close": [c for _, c in rows],
        }
    )


def _events(asset: str, rows: list[dict]) -> pl.DataFrame:
    out = []
    for r in rows:
        out.append({
            "asset": asset,
            "ex_date": dt.date.fromisoformat(r["ex_date"]),
            "dividend_per_share": r.get("dividend_per_share", 0.0),
            "per_share_bonus": r.get("per_share_bonus", 0.0),
            "allotment_ratio": r.get("allotment_ratio", 0.0),
            "allotment_price": r.get("allotment_price", 0.0),
        })
    return pl.DataFrame(out)


# ---------------- 正向：分红 ----------------

def test_pure_dividend_ratio():
    """除权前收 10 元、每股派 1 元 → ratio = 0.9。"""
    px = _prices("X", [("2020-01-02", 10.0), ("2020-01-03", 9.0)])
    ev = _events("X", [{"ex_date": "2020-01-03", "dividend_per_share": 1.0}])
    ratios, stats = event_ratios(px, ev)
    assert stats.events_in == 1
    assert stats.events_used == 1
    assert stats.events_skipped == 0
    assert ratios.height == 1
    assert ratios["ratio"][0] == pytest.approx(0.9)
    # 生效日就是除权日
    assert ratios["eff_date"][0] == dt.date(2020, 1, 3)


def test_dividend_plus_bonus_ratio():
    """前收 10 元、派 0.5 元、送 0.5 股 → (10-0.5)/(10*1.5) = 0.6333..."""
    px = _prices("X", [("2020-01-02", 10.0), ("2020-01-03", 6.5)])
    ev = _events("X", [{"ex_date": "2020-01-03",
                        "dividend_per_share": 0.5, "per_share_bonus": 0.5}])
    ratios, _ = event_ratios(px, ev)
    assert ratios["ratio"][0] == pytest.approx((10.0 - 0.5) / (10.0 * 1.5))


def test_allotment_ratio():
    """前收 10 元、10 配 2 股（每股 0.2 比例）、配股价 5 元 → (10+0.2*5)/(10*1.2)。"""
    px = _prices("X", [("2020-01-02", 10.0), ("2020-01-03", 9.0)])
    ev = _events("X", [{"ex_date": "2020-01-03",
                        "allotment_ratio": 0.2, "allotment_price": 5.0}])
    ratios, _ = event_ratios(px, ev)
    assert ratios["ratio"][0] == pytest.approx((10.0 + 0.2 * 5.0) / (10.0 * 1.2))


def test_bqfq_price_continuity():
    """后复权后，除权日的价格跳空应被抹平（收益率接近真实）。"""
    px = pl.DataFrame({
        "asset": ["X", "X", "X"],
        "date": [dt.date(2020, 1, 2), dt.date(2020, 1, 3), dt.date(2020, 1, 6)],
        "open": [10.0, 9.0, 9.2],
        "high": [10.0, 9.1, 9.3],
        "low": [10.0, 8.9, 9.1],
        "close": [10.0, 9.0, 9.2],
        "volume": [100.0, 100.0, 100.0],
        "amount": [1000.0, 900.0, 920.0],
    })
    ev = _events("X", [{"ex_date": "2020-01-03", "dividend_per_share": 1.0}])
    fac, _ = build_factors(px, ev, "bqfq")
    adj = apply_adjust(px, fac).sort("date")
    closes = adj["close"].to_list()
    # 除权日真实涨跌 = 9.0*(1/0.9)=10.0 → 与前一收 10.0 持平
    assert closes[1] == pytest.approx(10.0)
    assert closes[1] / closes[0] - 1 == pytest.approx(0.0, abs=1e-9)


# ---------------- 边界：非交易日 ----------------

def test_ex_date_on_weekend_maps_forward():
    """ex_date 落在周六 → 生效日顺延到周一。"""
    px = _prices("X", [("2020-01-03", 10.0), ("2020-01-06", 9.5)])  # 周五 -> 周一
    ev = _events("X", [{"ex_date": "2020-01-04", "dividend_per_share": 0.5}])
    ratios, stats = event_ratios(px, ev)
    assert stats.events_used == 1
    assert ratios["eff_date"][0] == dt.date(2020, 1, 6)
    assert ratios["ratio"][0] == pytest.approx(0.95)


# ---------------- 等价性：qfq vs bqfq ----------------

def test_qfq_bqfq_return_equivalence():
    """前复权与后复权收益率必须一致（仅绝对价格水平不同）。"""
    px = pl.DataFrame({
        "asset": ["X"] * 4,
        "date": [dt.date(2020, 1, d) for d in (2, 3, 6, 7)],
        "open": [10.0, 9.0, 9.2, 9.4],
        "high": [10.0, 9.1, 9.3, 9.5],
        "low": [10.0, 8.9, 9.1, 9.3],
        "close": [10.0, 9.0, 9.2, 9.4],
        "volume": [1.0, 1.0, 1.0, 1.0],
        "amount": [1.0, 1.0, 1.0, 1.0],
    })
    ev = _events("X", [{"ex_date": "2020-01-03", "dividend_per_share": 1.0}])
    out = {}
    for m in ("qfq", "bqfq"):
        fac, _ = build_factors(px, ev, m)
        adj = apply_adjust(px, fac).sort("date")
        c = adj["close"].to_list()
        out[m] = [c[i] / c[i - 1] - 1 for i in range(1, len(c))]
    for a, b in zip(out["qfq"], out["bqfq"]):
        assert a == pytest.approx(b, abs=1e-12)


# ---------------- 不变式：量额不复权 ----------------

def test_volume_amount_untouched():
    px = pl.DataFrame({
        "asset": ["X", "X"],
        "date": [dt.date(2020, 1, 2), dt.date(2020, 1, 3)],
        "open": [10.0, 9.0], "high": [10.0, 9.0],
        "low": [10.0, 9.0], "close": [10.0, 9.0],
        "volume": [1234.0, 5678.0],
        "amount": [12345.0, 56789.0],
    })
    ev = _events("X", [{"ex_date": "2020-01-03", "dividend_per_share": 1.0}])
    fac, _ = build_factors(px, ev, "bqfq")
    adj = apply_adjust(px, fac)
    assert adj["volume"].to_list() == [1234.0, 5678.0]
    assert adj["amount"].to_list() == [12345.0, 56789.0]
    # 价格被放大
    assert adj["close"][1] > 9.0


# ---------------- 负向对照 ----------------

def test_first_row_event_skipped():
    """事件落在首条数据上 → 无前收，必须跳过而不是猜。"""
    px = _prices("X", [("2020-01-02", 10.0), ("2020-01-03", 9.0)])
    ev = _events("X", [{"ex_date": "2020-01-02", "dividend_per_share": 1.0}])
    _, stats = event_ratios(px, ev)
    assert stats.events_used == 0
    assert stats.events_skipped == 1


def test_event_before_window_skipped():
    """事件早于窗口起点 → 无法算前收，跳过。"""
    px = _prices("X", [("2020-01-02", 10.0)])
    ev = _events("X", [{"ex_date": "2010-01-04", "dividend_per_share": 1.0}])
    _, stats = event_ratios(px, ev)
    assert stats.events_used == 0
    assert stats.events_skipped == 1


def test_absurd_ratio_skipped():
    """分红大于前收 → ratio <= 0，属数据异常，必须剔除。"""
    px = _prices("X", [("2020-01-02", 1.0), ("2020-01-03", 1.0)])
    ev = _events("X", [{"ex_date": "2020-01-03", "dividend_per_share": 5.0}])
    ratios, stats = event_ratios(px, ev)
    assert stats.events_used == 0
    assert stats.events_skipped == 1
    assert ratios.height == 0


def test_empty_events_yields_factor_one():
    """无事件时因子恒为 1，价格不变。"""
    px = pl.DataFrame({
        "asset": ["X", "X"], "date": [dt.date(2020, 1, 2), dt.date(2020, 1, 3)],
        "open": [10.0, 11.0], "high": [10.0, 11.0], "low": [10.0, 11.0],
        "close": [10.0, 11.0], "volume": [1.0, 1.0], "amount": [1.0, 1.0],
    })
    ev = pl.DataFrame(schema={"asset": pl.String, "ex_date": pl.Date,
                              "dividend_per_share": pl.Float64, "per_share_bonus": pl.Float64,
                              "allotment_ratio": pl.Float64, "allotment_price": pl.Float64})
    fac, stats = build_factors(px, ev, "bqfq")
    assert stats.events_used == 0
    assert fac["factor"].to_list() == [1.0, 1.0]
    adj = apply_adjust(px, fac)
    assert adj["close"].to_list() == [10.0, 11.0]


def test_missing_optional_event_columns_filled():
    """事件表只给分红列时，送配列按 0 处理，不得崩。"""
    px = _prices("X", [("2020-01-02", 10.0), ("2020-01-03", 9.0)])
    ev = pl.DataFrame({
        "asset": ["X"], "ex_date": [dt.date(2020, 1, 3)],
        "dividend_per_share": [1.0],
    })
    ratios, stats = event_ratios(px, ev)
    assert stats.events_used == 1
    assert ratios["ratio"][0] == pytest.approx(0.9)


def test_invalid_method_rejected():
    px = _prices("X", [("2020-01-02", 10.0)])
    ev = _events("X", [{"ex_date": "2020-01-03", "dividend_per_share": 1.0}])
    with pytest.raises(ValueError, match="method"):
        build_factors(px, ev, "hfq")  # type: ignore[arg-type]


def test_event_inside_window_only_affects_later_rows():
    """后复权：事件只影响其后行，之前行因子保持为 1。"""
    px = _prices("X", [
        ("2020-01-02", 10.0), ("2020-01-03", 9.0), ("2020-01-06", 9.2),
    ])
    ev = _events("X", [{"ex_date": "2020-01-03", "dividend_per_share": 1.0}])
    fac, _ = build_factors(px, ev, "bqfq")
    fac = fac.sort("date")
    assert fac["factor"][0] == pytest.approx(1.0)       # 事件前
    assert fac["factor"][1] == pytest.approx(1 / 0.9)   # 事件当日生效
    assert fac["factor"][2] == pytest.approx(1 / 0.9)   # 之后保持

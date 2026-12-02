"""
增量拉取新交易日覆盖率测试（v6.5，2026-12-02）。

回归根因：腾讯多日区间查询在收盘后可能只对少数标的返回最新交易日行情
（12-01 为 3/30，12-02 为 11/30），直接落盘会产生残缺分区；
append_partitioned 只写不存在分区，残缺分区会锁死后续回填。

这些是可失败断言：覆盖度退化立即红，含负向对照与回退分支。
"""
import sys
from datetime import date as _date
from pathlib import Path

import polars as pl
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from fetch_incremental import refetch_new_days  # noqa: E402

DAY = _date(2026, 12, 2)
OLD_DAY = _date(2026, 12, 1)


def _price(d: _date, n: int) -> pl.DataFrame:
    return pl.DataFrame({
        "date": [d] * n,
        "asset": [f"{i:06d}.SZ" for i in range(n)],
        "close": [float(i + 1) for i in range(n)],
        "volume": [100.0 + i for i in range(n)],
    })


class _FakeSource:
    def __init__(self, df: pl.DataFrame):
        self.df = df
        self.calls = []

    def load_history(self, codes, start, end, adjust):
        self.calls.append((start, end, adjust))
        return self.df


def test_precise_single_day_replaces_sparse_multi_day():
    """正例：单日 30 行替换多日 11 行，旧分区行不被改写。"""
    multi = pl.concat([_price(OLD_DAY, 1), _price(DAY, 11)], how="vertical")
    fake = _FakeSource(_price(DAY, 30))
    codes = [f"{i:06d}" for i in range(30)]

    out = refetch_new_days(
        multi, {OLD_DAY}, codes, lambda: fake
    )

    assert fake.calls == [("2026-12-02", "2026-12-02", "qfq")]
    assert out.filter(pl.col("date") == DAY).height == 30
    assert out.filter(pl.col("date") == OLD_DAY).height == 1
    assert out.filter(pl.col("date") == DAY)["close"].max() == 30.0


def test_negative_sparse_precise_refuses_write():
    """负向对照：单日与多日都残缺时必须拒绝，证明断言有效。"""
    multi = _price(DAY, 11)
    fake = _FakeSource(_price(DAY, 11))
    codes = [f"{i:06d}" for i in range(30)]

    with pytest.raises(RuntimeError, match="覆盖率不足"):
        refetch_new_days(multi, set(), codes, lambda: fake)


def test_falls_back_to_multi_when_precise_is_worse():
    """边界：单日比多日更差时保留多日结果，不误删数据。"""
    multi = _price(DAY, 11)
    fake = _FakeSource(_price(DAY, 5))
    codes = [f"{i:06d}" for i in range(10)]  # 阈值 9

    out = refetch_new_days(multi, set(), codes, lambda: fake)

    assert out.height == 11
    assert out["close"].max() == 11.0

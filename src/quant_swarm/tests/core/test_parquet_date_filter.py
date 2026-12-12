"""
L1 分区按日期过滤的回归测试（v6.24）。

背景：`ParquetDataSource.load_lazy` 曾直接用 `pl.lit("2026-12-01")` 与 Date 类型的
分区列比较，抛 `InvalidOperationError: cannot compare 'date' to a string`。
任何带 date=* 分区的表（fused / market_daily）都无法按日期区间加载。
本测试锁定修复：字符串日期须按列的实际 dtype 归一后再比较。

覆盖：
- Date 分区列 + 字符串日期边界 → 正常过滤
- Date 分区列 + date 对象边界 → 正常过滤
- 无边界 → 全量返回
- 越界区间 → 空结果（不得抛错）
"""
import datetime as dt

import polars as pl

from quant_swarm.core.data.contract import DEFAULT_DATA_CONTRACT
from quant_swarm.core.data.parquet_source import ParquetDataSource


def _write_partitions(root, dates, dtype):
    for d in dates:
        target = root / f"date={d}"
        target.mkdir(parents=True, exist_ok=True)
        if dtype == "date":
            day = dt.date.fromisoformat(d)
        else:
            day = d
        pl.DataFrame({
            "date": [day],
            "asset": ["600519.SH"],
            "close": [1.0],
        }).write_parquet(target / "data.parquet")


def _source(root, *, event_log):
    return ParquetDataSource(str(root), contract=DEFAULT_DATA_CONTRACT,
                             event_log=event_log)


def test_date_partition_with_string_bounds(tmp_event_log, tmp_path):
    _write_partitions(tmp_path, ["2026-12-01", "2026-12-02", "2026-12-03"], "date")
    df = _source(tmp_path, event_log=tmp_event_log).load_lazy(
        start_date="2026-12-02", end_date="2026-12-02"
    ).collect()
    assert df.height == 1
    assert df["date"][0] == dt.date(2026, 12, 2)


def test_date_partition_with_date_bounds(tmp_event_log, tmp_path):
    _write_partitions(tmp_path, ["2026-12-01", "2026-12-02"], "date")
    df = _source(tmp_path, event_log=tmp_event_log).load_lazy(
        start_date=dt.date(2026, 12, 2)
    ).collect()
    assert df.height == 1


def test_date_partition_no_bounds_returns_all(tmp_event_log, tmp_path):
    _write_partitions(tmp_path, ["2026-12-01", "2026-12-02", "2026-12-03"], "date")
    df = _source(tmp_path, event_log=tmp_event_log).load_lazy().collect()
    assert df.height == 3


def test_date_partition_out_of_range_is_empty(tmp_event_log, tmp_path):
    _write_partitions(tmp_path, ["2026-12-01"], "date")
    df = _source(tmp_path, event_log=tmp_event_log).load_lazy(start_date="2030-01-01").collect()
    assert df.height == 0


def test_string_partition_still_works(tmp_event_log, tmp_path):
    """分区键为字符串时，字符串边界必须仍然生效（不因修复而退化）。"""
    _write_partitions(tmp_path, ["2026-12-01", "2026-12-02"], "string")
    df = _source(tmp_path, event_log=tmp_event_log).load_lazy(
        start_date="2026-12-02", end_date="2026-12-02"
    ).collect()
    assert df.height == 1

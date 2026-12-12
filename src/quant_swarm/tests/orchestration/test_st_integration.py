"""v6.24：巨潮 ST 区间表接入 L1 加载主链路的端到端测试。

关键点：
1. ST 表存在时自动启用，无需调用方记得传参——否则回测仍按 ±10% 撮合 ST 段。
2. 过滤前后 data_version_hash 必须不同，否则回测指纹无法区分两种数据口径。
3. 显式传空表可关闭自动加载（诊断/对照实验用）。
"""
import numpy as np
import polars as pl

from quant_swarm.core.data import (
    DataLayout, IngestPipeline, generate_synthetic_data,
)
from quant_swarm.orchestration.data_loading import (
    load_panel_from_parquet, load_panel_multi_source, load_st_intervals,
)


def _setup(tmp_path, *, event_log):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(120, 10, seed=7)
    IngestPipeline(layout, event_log=event_log).ingest_dataframe(df, source_id="price")
    return layout, df


def _write_intervals(layout, asset, start, end):
    d = layout.parquet_dir / "st_intervals"
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "asset": [asset],
            "start_date": [start],
            "end_date": [end],
            "flag": ["ST"],
        },
        schema={
            "asset": pl.Utf8,
            "start_date": pl.Date,
            "end_date": pl.Date,
            "flag": pl.Utf8,
        },
    ).write_parquet(d / "data.parquet")


def test_load_st_intervals_missing_returns_none(tmp_path):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    assert load_st_intervals(layout) is None


def test_ftshare_intervals_take_priority(tmp_path):
    """FTShare 结构化历史优先于巨潮表，且只返回下游需要的 4 列。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    _write_intervals(layout, "A", "2020-01-01", "2020-01-02")  # 巨潮表

    d = layout.parquet_dir / "st_intervals_ftshare"
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "asset": ["FT"],
            "start_date": ["2021-01-01"],
            "end_date": [None],
            "flag": ["*ST"],
            "publish_date": ["2020-12-31"],
            "reason": ["test"],
        },
        schema={
            "asset": pl.Utf8,
            "start_date": pl.Utf8,
            "end_date": pl.Utf8,
            "flag": pl.Utf8,
            "publish_date": pl.Utf8,
            "reason": pl.Utf8,
        },
    ).write_parquet(d / "data.parquet")

    iv = load_st_intervals(layout)
    assert iv["asset"].to_list() == ["FT"]
    assert iv.columns == ["asset", "start_date", "end_date", "flag"]


def test_st_intervals_auto_filter_multi_source(tmp_event_log, tmp_path):
    """ST 表落盘后，多源主链路应自动把该标的整段剔除。"""
    layout, df = _setup(tmp_path, event_log=tmp_event_log)
    asset = sorted(df["asset"].unique().to_list())[0]
    all_dates = sorted(df["date"].unique().to_list())
    _write_intervals(layout, asset, all_dates[0], all_dates[-1])

    iv = load_st_intervals(layout)
    assert iv is not None and iv.height == 1

    loaded = load_panel_multi_source("price", layout=layout, event_log=tmp_event_log)
    assert loaded.n_assets == 9  # 10 - 1 只 ST
    assert asset not in loaded.panel.assets


def test_st_intervals_change_version_hash(tmp_event_log, tmp_path):
    """过滤前后的回测指纹必须不同，否则无法区分口径。"""
    layout, df = _setup(tmp_path, event_log=tmp_event_log)
    asset = sorted(df["asset"].unique().to_list())[0]
    all_dates = sorted(df["date"].unique().to_list())

    before = load_panel_multi_source("price", layout=layout, event_log=tmp_event_log)
    _write_intervals(layout, asset, all_dates[0], all_dates[-1])
    after = load_panel_multi_source("price", layout=layout, event_log=tmp_event_log)
    assert after.data_version_hash != before.data_version_hash


def test_explicit_empty_intervals_disables_st_filter(tmp_event_log, tmp_path):
    """显式传空区间表应关闭自动加载（对照实验）。"""
    layout, df = _setup(tmp_path, event_log=tmp_event_log)
    asset = sorted(df["asset"].unique().to_list())[0]
    all_dates = sorted(df["date"].unique().to_list())
    _write_intervals(layout, asset, all_dates[0], all_dates[-1])

    loaded = load_panel_multi_source(
        "price", layout=layout, st_intervals=pl.DataFrame(),
    event_log=tmp_event_log)
    assert loaded.n_assets == 10
    assert asset in loaded.panel.assets


def test_single_source_loader_also_applies_st(tmp_event_log, tmp_path):
    """单源加载器行为保持一致：ST 表存在即过滤。"""
    layout, df = _setup(tmp_path, event_log=tmp_event_log)
    asset = sorted(df["asset"].unique().to_list())[0]
    all_dates = sorted(df["date"].unique().to_list())
    _write_intervals(layout, asset, all_dates[0], all_dates[-1])

    loaded = load_panel_from_parquet("price", layout=layout, event_log=tmp_event_log)
    assert loaded.n_assets == 9
    assert asset not in loaded.panel.assets


def test_st_intervals_partial_period_keeps_other_dates(tmp_event_log, tmp_path):
    """只覆盖部分日期的区间：标的保留，仅区间内格子被剔除。"""
    layout, df = _setup(tmp_path, event_log=tmp_event_log)
    asset = sorted(df["asset"].unique().to_list())[0]
    all_dates = sorted(df["date"].unique().to_list())
    _write_intervals(layout, asset, all_dates[10], all_dates[20])

    loaded = load_panel_multi_source("price", layout=layout, event_log=tmp_event_log)
    assert loaded.n_assets == 10  # 标的仍在
    assert loaded.n_dates == len(all_dates)
    # 该标的恰好在区间内 11 天为 NaN，其余标的无缺失
    close = loaded.panel.fields["close"]
    idx = list(loaded.panel.assets).index(asset)
    assert int(np.isnan(close[:, idx]).sum()) == 11
    others = [i for i in range(10) if i != idx]
    assert int(np.isnan(close[:, others]).sum()) == 0

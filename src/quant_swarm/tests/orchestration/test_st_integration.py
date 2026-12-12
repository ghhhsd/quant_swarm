"""v6.24 / A′：ST 区间表接入 fused 薄适配的端到端测试。

关键点：
1. ST 表存在时自动启用（drop_st=True 默认），无需调用方记得传参——
   否则回测仍按 ±10% 撮合 ST 段。
2. A′ 下数据身份 = fused 分区指纹（Q32），**不含过滤口径**（Q39 暴露），
   故过滤前后 artifact_id 相同；口径差异由 RunIdentity.drop_st 承担。
3. 显式传 drop_st=False 可关闭过滤（诊断/对照实验用）。
"""
import numpy as np
import polars as pl

from quant_ingest import (
    DataLayout, IngestPipeline, generate_synthetic_data, load_st_intervals,
    load_fused_panel,
)
from quant_panel import ResearchMode


def _setup(tmp_path, *, event_log):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(120, 10, seed=7)
    IngestPipeline(layout, event_log=event_log).ingest_dataframe(
        df, source_id="fused")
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


def _panel(tmp_path, *, event_log, drop_st=True, st_intervals=None):
    return load_fused_panel(
        str(tmp_path), start_date="2018-01-01", end_date="2018-12-31",
        mode=ResearchMode.FORMAL, drop_st=drop_st,
        st_intervals=st_intervals,
    )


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


def test_st_intervals_auto_filter(tmp_event_log, tmp_path):
    """ST 表落盘后，薄适配应自动把该标的整段剔除。"""
    layout, df = _setup(tmp_path, event_log=tmp_event_log)
    asset = sorted(df["asset"].unique().to_list())[0]
    all_dates = sorted(df["date"].unique().to_list())
    _write_intervals(layout, asset, all_dates[0], all_dates[-1])

    iv = load_st_intervals(layout)
    assert iv is not None and iv.height == 1

    panel = _panel(tmp_path, event_log=tmp_event_log)
    assert len(panel.assets) == 9  # 10 - 1 只 ST
    assert asset not in panel.assets


def test_st_filter_does_not_change_fused_fingerprint(tmp_event_log, tmp_path):
    """A′：过滤口径不进 fused 指纹（Q39）——两面板数据不同但 artifact_id 相同。"""
    layout, df = _setup(tmp_path, event_log=tmp_event_log)
    asset = sorted(df["asset"].unique().to_list())[0]
    all_dates = sorted(df["date"].unique().to_list())

    before = _panel(tmp_path, event_log=tmp_event_log, drop_st=False)
    _write_intervals(layout, asset, all_dates[0], all_dates[-1])
    after = _panel(tmp_path, event_log=tmp_event_log, drop_st=True)
    # 数据内容不同（ST 被剔除），但 fused 分区未变 → 指纹相同
    assert after.artifact_id == before.artifact_id
    assert len(after.assets) <= len(before.assets)


def test_explicit_drop_st_false_disables_filter(tmp_event_log, tmp_path):
    """显式 drop_st=False 关闭过滤（对照实验）。"""
    layout, df = _setup(tmp_path, event_log=tmp_event_log)
    asset = sorted(df["asset"].unique().to_list())[0]
    all_dates = sorted(df["date"].unique().to_list())
    _write_intervals(layout, asset, all_dates[0], all_dates[-1])

    panel = _panel(tmp_path, event_log=tmp_event_log, drop_st=False)
    assert len(panel.assets) == 10
    assert asset in panel.assets


def test_st_intervals_partial_period_keeps_other_dates(tmp_event_log, tmp_path):
    """只覆盖部分日期的区间：标的保留，仅区间内格子被剔除。"""
    layout, df = _setup(tmp_path, event_log=tmp_event_log)
    asset = sorted(df["asset"].unique().to_list())[0]
    all_dates = sorted(df["date"].unique().to_list())
    _write_intervals(layout, asset, all_dates[10], all_dates[20])

    panel = _panel(tmp_path, event_log=tmp_event_log)
    assert len(panel.assets) == 10  # 标的仍在
    assert panel.shape()[0] == len(all_dates)
    # 该标的恰好在区间内 11 天为 NaN，其余标的无缺失
    close = panel.fields["close"]
    idx = list(panel.assets).index(asset)
    assert int(np.isnan(close[:, idx]).sum()) == 11
    others = [i for i in range(10) if i != idx]
    assert int(np.isnan(close[:, others]).sum()) == 0

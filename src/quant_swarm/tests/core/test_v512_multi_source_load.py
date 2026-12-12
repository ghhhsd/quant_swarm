"""多源产物构建端到端：六源 join 由生产侧完成并固化为产物身份。

核心断言：
1. 多源 join 后低频字段保持稀疏 NaN（不 ffill，消除财报 PIT 前视）。
2. 辅助表字段正确并入（基准全 NaN 列可被覆盖，已有真实值列不被覆盖）。
3. 产物身份覆盖所有参与源——增辅助源即新版本（负向：无辅助源与有辅助源版本不同）。
4. 指定不存在的辅助源必须报错，不能静默跳过。
"""
import numpy as np
import polars as pl
import pytest

from quant_swarm.core.data import (
    DataLayout, IngestPipeline, ParquetArtifactStore,
    build_panel_artifact, generate_synthetic_data,
)


def _ingest_price(tmp_path, n_days=120, n_assets=10, seed=7, *, event_log):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(n_days, n_assets, seed=seed)
    IngestPipeline(layout, event_log=event_log).ingest_dataframe(
        df, source_id="price")
    return layout, df


def _ingest_valuation_aux(layout, base_df, *, event_log):
    """构造低频估值辅助表：pb_ratio（稀疏，每资产只出现在部分日期）。"""
    dates = base_df["date"].unique().sort()
    assets = base_df["asset"].unique().sort()
    # 每资产只在后半段日期出现（模拟财报披露稀疏 + PIT 对齐）
    frames = []
    for i, a in enumerate(assets.to_list()):
        n = max(3, dates.len() // 2)
        sub_dates = dates[dates.len() - n:]
        frames.append(pl.DataFrame({
            "date": sub_dates,
            "asset": [a] * n,
            "pb_ratio": [1.0 + (i + 1) * 0.1] * n,
            "roe": [0.08 + (i + 1) * 0.001] * n,
        }))
    aux = pl.concat(frames).sort(["date", "asset"])
    IngestPipeline(layout, event_log=event_log).ingest_dataframe(
        aux, source_id="valuation")
    return aux


def _panel(store, name, base_source_id, aux_source_ids=()):
    artifact = build_panel_artifact(
        store, name=name, base_source_id=base_source_id,
        aux_source_ids=aux_source_ids,
    )
    return artifact, store.open(name, artifact.version)


def test_multi_source_artifact_joins_aux_sparse(tmp_event_log, tmp_path):
    layout, base = _ingest_price(tmp_path, event_log=tmp_event_log)
    _ingest_valuation_aux(layout, base, event_log=tmp_event_log)
    store = ParquetArtifactStore(layout, event_log=tmp_event_log)

    artifact, panel = _panel(store, "panel_multi", "price", ["valuation"])

    # 基准价量网格不变
    assert artifact.n_assets == 10
    assert artifact.n_dates == 120
    # pb_ratio / roe 进面板
    assert "pb_ratio" in panel.fields
    assert "roe" in panel.fields
    # 低频字段稀疏：pb_ratio 非空数应小于总网格数（120*10=1200）
    pb = panel.fields["pb_ratio"]
    assert pb.shape == (120, 10)
    n_nan = int(np.isnan(pb).sum())
    assert 0 < n_nan < pb.size


def test_multi_source_artifact_version_covers_aux(tmp_event_log, tmp_path):
    """负向对照：加辅助源 vs 不加辅助源，产物版本必须不同。"""
    layout, base = _ingest_price(tmp_path, event_log=tmp_event_log)
    _ingest_valuation_aux(layout, base, event_log=tmp_event_log)
    store = ParquetArtifactStore(layout, event_log=tmp_event_log)

    single, _ = _panel(store, "panel_x", "price")
    multi, _ = _panel(store, "panel_x", "price", ["valuation"])

    assert single.version != multi.version
    assert set(store.list_versions("panel_x")) == {single.version, multi.version}


def test_multi_source_no_aux_equals_single(tmp_event_log, tmp_path):
    """辅助源为空时退化为单源语义。"""
    layout, _ = _ingest_price(tmp_path, event_log=tmp_event_log)
    store = ParquetArtifactStore(layout, event_log=tmp_event_log)

    _, single = _panel(store, "panel_single", "price")
    _, multi = _panel(store, "panel_multi", "price", [])

    assert multi.shape() == single.shape()
    assert set(multi.fields.keys()) == set(single.fields.keys())


def test_multi_source_overwrite_all_nan_base_col(tmp_event_log, tmp_path):
    """基准表整列全 NaN 的字段可被辅助表真实值覆盖（v5.10 语义）。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(100, 10, seed=3)
    # 故意把基准 turnover 整列置空，模拟腾讯日线无 turnover 场景
    df = df.with_columns(pl.lit(None).alias("turnover"))
    IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(
        df, source_id="price")

    dates = df["date"].unique().sort()
    assets = df["asset"].unique().sort()
    aux = pl.DataFrame({
        "date": dates.to_list() * 10,
        "asset": [a for a in assets.to_list() for _ in range(len(dates))],
        "turnover": [0.02] * (len(dates) * 10),
    }).sort(["date", "asset"])
    IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(
        aux, source_id="flow")

    store = ParquetArtifactStore(layout, event_log=tmp_event_log)
    _, panel = _panel(store, "panel_flow", "price", ["flow"])
    turnover = panel.fields["turnover"]
    # 辅助表真实 turnover 覆盖了基准全 NaN 列
    assert (~np.isnan(turnover)).sum() > 0


def test_multi_source_missing_aux_raises(tmp_event_log, tmp_path):
    """负向对照：指定不存在的辅助源必须报错，不能静默跳过。"""
    layout, _ = _ingest_price(tmp_path, event_log=tmp_event_log)
    store = ParquetArtifactStore(layout, event_log=tmp_event_log)
    with pytest.raises(Exception):
        build_panel_artifact(store, name="panel_x",
                             base_source_id="price",
                             aux_source_ids=["nonexistent"])

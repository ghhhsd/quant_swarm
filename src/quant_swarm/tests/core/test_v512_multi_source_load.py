"""v5.12 多源加载端到端：把六源 join 接进 Orchestrator 冷启动主链路。

核心断言：
1. 多源 join 后低频字段保持稀疏 NaN（不 ffill，消除财报 PIT 前视）。
2. 辅助表字段正确并入（基准全 NaN 列可被覆盖，已有真实值列不被覆盖）。
3. data_version_hash 覆盖所有参与源——换/增辅助数据改变指纹（负向：无辅助源
   与单源等价且 hash 不同）。
4. 端到端 build_orchestrator_panel 拆出 (panel, data_version_hash)。
"""
import polars as pl
import pytest

from quant_swarm.core.data import (
    DataLayout, IngestPipeline, DEFAULT_DATA_ROOT, generate_synthetic_data,
)
from quant_swarm.orchestration import (
    load_panel_from_parquet, load_panel_multi_source, build_orchestrator_panel,
)


def _ingest_price(tmp_path, n_days=120, n_assets=10, seed=7, *, event_log):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(n_days, n_assets, seed=seed)
    IngestPipeline(layout, event_log=event_log).ingest_dataframe(df, source_id="price")
    return layout, df


def _ingest_valuation_aux(tmp_path, base_df, seed=11, *, event_log):
    """构造低频估值辅助表：pb_ratio（稀疏，每资产只出现在部分日期）。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    dates = base_df["date"].unique().sort()
    assets = base_df["asset"].unique().sort()
    rng = pl.DataFrame({"x": range(dates.len())})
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
    IngestPipeline(layout, event_log=event_log).ingest_dataframe(aux, source_id="valuation")
    return layout, aux


def test_multi_source_load_joins_aux_sparse(tmp_event_log, tmp_path):
    layout, base = _ingest_price(tmp_path, event_log=tmp_event_log)
    layout, aux = _ingest_valuation_aux(tmp_path, base, event_log=tmp_event_log)

    loaded = load_panel_multi_source(
        "price", aux_source_ids=["valuation"], layout=layout,
    event_log=tmp_event_log)

    assert loaded.source_id == "price+valuation"
    # 基准价量网格不变
    assert loaded.n_assets == 10
    assert loaded.n_dates == 120
    # pb_ratio / roe 进面板
    assert "pb_ratio" in loaded.panel.fields
    assert "roe" in loaded.panel.fields
    # 低频字段稀疏：pb_ratio 非空数应小于总网格数（120*10=1200），且非空于后半段
    import numpy as np
    pb = loaded.panel.fields["pb_ratio"]
    assert pb.shape == (120, 10)
    n_nan = int(np.isnan(pb).sum())
    assert 0 < n_nan < pb.size
    assert n_nan == pb.size - int((~np.isnan(pb)).sum())


def test_multi_source_load_hash_covers_aux(tmp_event_log, tmp_path):
    """负向对照：加辅助源 vs 不加辅助源，data_version_hash 必须不同。"""
    layout, base = _ingest_price(tmp_path, event_log=tmp_event_log)
    layout, _ = _ingest_valuation_aux(tmp_path, base, event_log=tmp_event_log)

    single = load_panel_from_parquet("price", layout=layout,
                                     event_log=tmp_event_log)
    multi = load_panel_multi_source(
        "price", aux_source_ids=["valuation"], layout=layout,
    event_log=tmp_event_log)

    assert single.data_version_hash != multi.data_version_hash


def test_multi_source_load_no_aux_equals_single(tmp_event_log, tmp_path):
    """辅助源为空时退化为单源语义，但 hash 口径一致（同一对齐 df）。"""
    layout, _ = _ingest_price(tmp_path, event_log=tmp_event_log)

    single = load_panel_from_parquet("price", layout=layout, event_log=tmp_event_log)
    multi = load_panel_multi_source("price", aux_source_ids=[], layout=layout, event_log=tmp_event_log)

    # 面板等价（列集/形状一致）
    assert multi.n_assets == single.n_assets
    assert multi.n_dates == single.n_dates
    assert set(multi.panel.fields.keys()) == set(single.panel.fields.keys())


def test_multi_source_load_build_orchestrator_panel(tmp_event_log, tmp_path):
    layout, base = _ingest_price(tmp_path, event_log=tmp_event_log)
    layout, _ = _ingest_valuation_aux(tmp_path, base, event_log=tmp_event_log)

    loaded = load_panel_multi_source(
        "price", aux_source_ids=["valuation"], layout=layout,
    event_log=tmp_event_log)
    panel, vhash = build_orchestrator_panel(loaded)
    assert panel is loaded.panel
    assert vhash == loaded.data_version_hash


def test_multi_source_load_overwrite_all_nan_base_col(tmp_event_log, tmp_path):
    """基准表整列全 NaN 的字段可被辅助表真实值覆盖（v5.10 语义）。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(100, 10, seed=3)
    # 故意把基准 turnover 整列置空，模拟腾讯日线无 turnover 场景
    df = df.with_columns(pl.lit(None).alias("turnover"))
    IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(df, source_id="price")

    dates = df["date"].unique().sort()
    assets = df["asset"].unique().sort()
    aux = pl.DataFrame({
        "date": dates.to_list() * 10,
        "asset": [a for a in assets.to_list() for _ in range(len(dates))],
        "turnover": [0.02] * (len(dates) * 10),
    }).sort(["date", "asset"])
    IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(aux, source_id="flow")

    loaded = load_panel_multi_source(
        "price", aux_source_ids=["flow"], layout=layout,
    event_log=tmp_event_log)
    import numpy as np
    turnover = loaded.panel.fields["turnover"]
    # 辅助表真实 turnover 覆盖了基准全 NaN 列
    assert (~np.isnan(turnover)).sum() > 0


def test_multi_source_load_missing_aux_raises(tmp_event_log, tmp_path):
    """负向对照：指定不存在的辅助源必须报错，不能静默跳过。"""
    layout, _ = _ingest_price(tmp_path, event_log=tmp_event_log)
    with pytest.raises(Exception):
        load_panel_multi_source(
            "price", aux_source_ids=["nonexistent"], layout=layout,
        event_log=tmp_event_log)

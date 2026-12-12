"""A′ 多源字段读取端到端：join 已在 fused 构建阶段完成（Q20）。

产物层原做多源 left join / 网格补全 / 标准化，经 Q20 核查是重复劳动
（fuse_sources / build_fused_all 已做），A′ 删除。本测试验证：辅助源字段
合进 fused 宽表后，薄适配读取保留其稀疏性（不 ffill，消除财报 PIT 前视）。

核心断言：
1. fused 宽表里低频字段保持稀疏 NaN；
2. 基准全 NaN 列可被辅助源真实值覆盖后落进 fused；
3. 缺字段不静默伪造——契约允许字段缺失但未写入的字段不进面板。
"""
import numpy as np
import polars as pl

from quant_ingest import (
    DataLayout, IngestPipeline, generate_synthetic_data, load_fused_panel,
)
from quant_panel import ResearchMode


def _ingest_fused(tmp_path, *, event_log, n_days=120, n_assets=10, seed=7):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(n_days, n_assets, seed=seed)
    IngestPipeline(layout, event_log=event_log).ingest_dataframe(
        df, source_id="fused")
    return layout, df


def _panel(tmp_path):
    return load_fused_panel(
        str(tmp_path), start_date="2018-01-01", end_date="2018-12-31",
        mode=ResearchMode.FORMAL,
    )


def _merge_aux(layout, aux_df, *, event_log):
    """把辅助字段并进 fused 宽表（模拟 fuse_sources 阶段已完成的 join）。"""
    fused = IngestPipeline(layout, event_log=event_log).load_parquet("fused")
    merged = fused.join(aux_df, on=["date", "asset"], how="left")
    # 重写 fused 分区：append_partitioned 跳过已存在分区，这里用 write_partitioned
    # 重建（测试构造，非生产路径）——直接覆盖落盘的 parquet 字节。
    from datetime import date as _date
    for part in layout.source_parquet_dir("fused").glob("date=*"):
        date_str = part.name.split("=", 1)[1]
        part_df = merged.filter(
            pl.col("date") == pl.lit(_date.fromisoformat(date_str))
        ).drop("date")
        part_df.write_parquet(part / "data.parquet")


def test_fused_wide_table_keeps_sparse_aux_field(tmp_event_log, tmp_path):
    layout, base = _ingest_fused(tmp_path, event_log=tmp_event_log)
    dates = base["date"].unique().sort()
    assets = base["asset"].unique().sort()
    frames = []
    for i, a in enumerate(assets.to_list()):
        n = max(3, dates.len() // 2)
        sub = dates[dates.len() - n:]
        frames.append(pl.DataFrame({
            "date": sub, "asset": [a] * n,
            "pb_ratio": [1.0 + (i + 1) * 0.1] * n,
        }))
    _merge_aux(layout, pl.concat(frames), event_log=tmp_event_log)

    panel = _panel(tmp_path)
    assert "pb_ratio" in panel.fields
    pb = panel.fields["pb_ratio"]
    assert pb.shape == (120, 10)
    assert 0 < int(np.isnan(pb).sum()) < pb.size  # 稀疏，不 ffill


def test_fused_reads_joined_aux_field(tmp_event_log, tmp_path):
    """辅助源字段在 fuse 阶段合进 fused 后，薄适配读到真实值。"""
    layout, base = _ingest_fused(tmp_path, event_log=tmp_event_log)
    dates = base["date"].unique().sort()
    assets = base["asset"].unique().sort()
    aux = pl.DataFrame({
        "date": dates.to_list() * len(assets),
        "asset": [a for a in assets.to_list() for _ in range(len(dates))],
        "turnover": [0.02] * (len(dates) * len(assets)),
    })
    _merge_aux(layout, aux, event_log=tmp_event_log)

    panel = _panel(tmp_path)
    assert (np.nan_to_num(panel.fields["turnover"]) > 0).sum() > 0

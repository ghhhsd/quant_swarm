"""冷启动：组合根在生产侧物化产物，研究侧只吃钉版本的 Panel。

设计决策：研究入口不再持有任何数据来源参数——"用哪张表、什么口径"由组合根
在生产侧决定并固化进产物身份。无 L1 数据时构建直接失败（不静默回退合成）。
"""
import polars as pl
import pytest

from quant_ingest import (
    DataLayout, IngestPipeline, ParquetArtifactStore,
    build_panel_artifact, generate_synthetic_data,
    DEFAULT_BASE_SOURCE_ID,
)
from quant_swarm.orchestration.run_min_kernel import run_min_kernel


def _ingest_fused(tmp_path, *, event_log):
    """用合成数据模拟 fused 单表落盘（v5.13 起主链路只读 fused）。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    base = generate_synthetic_data(120, 10, seed=7)
    # 合成数据已含 18 个契约字段；直接作为融合表落盘。
    # 留出估值/财报/资金流的真实值，模拟六源 join 后的宽表。
    dates = base["date"].unique().sort()
    assets = base["asset"].unique().sort()
    n = len(dates) * len(assets)
    fused = base.join(
        pl.DataFrame({
            "date": dates.to_list() * len(assets),
            "asset": [a for a in assets.to_list() for _ in range(len(dates))],
            "market_cap": [1e11] * n,
            "pe_ratio": [20.0] * n,
            "pb_ratio": [2.0] * n,
            "ps_ratio": [3.0] * n,
            "turnover": [0.02] * n,
            "main_net_inflow": [1e8] * n,
            "roe": [0.1] * n,
            "gross_margin": [0.3] * n,
            "yoy_revenue_growth": [0.15] * n,
        }),
        on=["date", "asset"], how="left",
    )
    IngestPipeline(layout, event_log=event_log).ingest_dataframe(
        fused, source_id="fused")
    return layout


def _store(layout, *, event_log):
    return ParquetArtifactStore(layout, event_log=event_log)


def test_missing_source_raises(tmp_path, tmp_event_log):
    """L1 无数据时构建必须失败，不静默回退合成数据。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()  # 空 layout，无任何源
    with pytest.raises(Exception):
        build_panel_artifact(_store(layout, event_log=tmp_event_log),
                             name="panel_x",
                             base_source_id=DEFAULT_BASE_SOURCE_ID)


def test_cold_start_runs_on_fused_artifact(tmp_event_log, tmp_path):
    """fused 落盘 → 生产侧物化产物 → 研究侧钉版本打开并跑最小内核。"""
    from quant_panel import ResearchMode
    layout = _ingest_fused(tmp_path, event_log=tmp_event_log)
    store = _store(layout, event_log=tmp_event_log)
    artifact = build_panel_artifact(store, name="panel_fused",
                                    base_source_id=DEFAULT_BASE_SOURCE_ID)
    panel = store.open("panel_fused", artifact.version)

    result = run_min_kernel(panel, verbose=False, mode=ResearchMode.FORMAL,
                            event_log=tmp_event_log)
    assert result["panel"] is panel
    assert result["panel"].shape() == (120, 10)
    assert result["artifact_id"] == artifact.version


def test_default_base_source_is_fused():
    """主链路默认基准源固定为 fused 单表（v5.13 起），保持不可缩。"""
    assert DEFAULT_BASE_SOURCE_ID == "fused"

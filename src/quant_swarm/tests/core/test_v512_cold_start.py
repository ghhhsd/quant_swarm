"""v5.12 冷启动切到 L1 多源：显式 opt-in 行为测试。

设计决策（方案 A）：run_min_kernel 默认仍合成数据（确定性/可重复），
只有显式传 data_source="l1_multi" 才走六源多源加载；无 L1 数据时抛错
（不静默回退，避免"有数据 vs 无数据"环境相关的非确定行为）。
"""
import polars as pl
import pytest

from quant_swarm.core.data import (
    DataLayout, IngestPipeline, generate_synthetic_data,
)
from quant_swarm.orchestration.run_min_kernel import run_min_kernel
from quant_swarm.orchestration import DEFAULT_MULTI_SOURCE


def _ingest_six_source(tmp_path, *, event_log):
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
    IngestPipeline(layout, event_log=event_log).ingest_dataframe(fused, source_id="fused")
    return layout


def test_default_is_synthetic(tmp_event_log, ):
    """默认 data_source 仍是合成数据，n_assets 由参数控制（不隐式探测 L1）。"""
    result = run_min_kernel(n_days=120, n_assets=10, verbose=False, event_log=tmp_event_log)
    assert result["data_source"] == "synthetic"
    assert result["panel"].shape() == (120, 10)


def test_l1_multi_without_data_raises(tmp_path):
    """显式 l1_multi 但无 L1 数据 → 抛错，不静默回退合成。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()  # 空 layout，无任何源
    with pytest.raises(Exception):
        run_min_kernel(data_source="l1_multi", layout=layout, verbose=False)


def test_l1_multi_loads_real_fused_source(tmp_event_log, tmp_path):
    """fused 单表落盘后，data_source="l1_multi" 走真实单表加载。"""
    layout = _ingest_six_source(tmp_path, event_log=tmp_event_log)
    result = run_min_kernel(event_log=tmp_event_log, 
        data_source="l1_multi", layout=layout, verbose=False,
    )
    assert result["data_source"] == "l1_multi"
    # fused 基准有 10 资产 × 120 天
    assert result["panel"].shape() == (120, 10)
    # 数据版本哈希已回传（真实数据指纹）
    assert result["data_version_hash"]


def test_unknown_data_source_raises(tmp_event_log, tmp_path):
    """未知 data_source 必须抛错。"""
    with pytest.raises(ValueError):
        run_min_kernel(data_source="bogus", verbose=False, event_log=tmp_event_log)


def test_default_multi_source_is_fused():
    """DEFAULT_MULTI_SOURCE 固定为 fused 单源（v5.13 起），保持不可缩。"""
    assert DEFAULT_MULTI_SOURCE["base"] == "fused"
    assert DEFAULT_MULTI_SOURCE["aux"] == []

"""v5.12 冷启动切到 L1 多源：显式 opt-in 行为测试。

设计决策（方案 A）：run_min_kernel 默认仍合成数据（确定性/可重复），
只有显式传 data_source="l1_multi" 才走六源多源加载；无 L1 数据时抛错
（不静默回退，避免"有数据 vs 无数据"环境相关的非确定行为）。
"""
import polars as pl
import pytest

from core.data import (
    DataLayout, IngestPipeline, generate_synthetic_data,
)
from orchestration.run_min_kernel import run_min_kernel
from orchestration import DEFAULT_MULTI_SOURCE


def _ingest_six_source(tmp_path):
    """用合成数据模拟六源落盘（tencent_price 基准 + 4 辅助源）。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    base = generate_synthetic_data(120, 10, seed=7)
    IngestPipeline(layout).ingest_dataframe(base, source_id="tencent_price")

    dates = base["date"].unique().sort()
    assets = base["asset"].unique().sort()
    n = len(dates) * len(assets)

    # 估值源（baostock）：turnover + pe/pb/ps
    bs_val = pl.DataFrame({
        "date": dates.to_list() * len(assets),
        "asset": [a for a in assets.to_list() for _ in range(len(dates))],
        "turnover": [0.02] * n,
        "pe_ratio": [20.0] * n,
        "pb_ratio": [2.0] * n,
        "ps_ratio": [3.0] * n,
    }).sort(["date", "asset"])
    IngestPipeline(layout).ingest_dataframe(bs_val, source_id="baostock_valuation")

    # 估值源（ftshare）：market_cap
    ft_val = pl.DataFrame({
        "date": dates.to_list() * len(assets),
        "asset": [a for a in assets.to_list() for _ in range(len(dates))],
        "market_cap": [1e11] * n,
    }).sort(["date", "asset"])
    IngestPipeline(layout).ingest_dataframe(ft_val, source_id="ftshare_valuation")

    # 财报 PIT：稀疏（后半段）
    frames = []
    for a in assets.to_list():
        sub = dates[dates.len() // 2:]
        frames.append(pl.DataFrame({
            "date": sub, "asset": [a] * sub.len(),
            "roe": [0.1] * sub.len(),
            "gross_margin": [0.3] * sub.len(),
            "yoy_revenue_growth": [0.15] * sub.len(),
        }))
    fund = pl.concat(frames).sort(["date", "asset"])
    IngestPipeline(layout).ingest_dataframe(fund, source_id="baostock_fundamental_pit")

    # 资金流：稀疏（后半段）
    ft_flow = pl.DataFrame({
        "date": dates[dates.len() // 2:].to_list() * len(assets),
        "asset": [a for a in assets.to_list()
                  for _ in range(dates.len() // 2)],
        "main_net_inflow": [1e8] * (dates.len() // 2 * len(assets)),
    }).sort(["date", "asset"])
    IngestPipeline(layout).ingest_dataframe(ft_flow, source_id="ftshare_capital_flow")

    return layout


def test_default_is_synthetic():
    """默认 data_source 仍是合成数据，n_assets 由参数控制（不隐式探测 L1）。"""
    result = run_min_kernel(n_days=120, n_assets=10, verbose=False)
    assert result["data_source"] == "synthetic"
    assert result["panel"].shape() == (120, 10)


def test_l1_multi_without_data_raises(tmp_path):
    """显式 l1_multi 但无 L1 数据 → 抛错，不静默回退合成。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()  # 空 layout，无任何源
    with pytest.raises(Exception):
        run_min_kernel(data_source="l1_multi", layout=layout, verbose=False)


def test_l1_multi_loads_real_six_source(tmp_path):
    """六源落盘后，data_source="l1_multi" 走真实多源加载。"""
    layout = _ingest_six_source(tmp_path)
    result = run_min_kernel(
        data_source="l1_multi", layout=layout, verbose=False,
    )
    assert result["data_source"] == "l1_multi"
    # 六源基准 tencent_price 有 10 资产 × 120 天
    assert result["panel"].shape() == (120, 10)
    # 数据版本哈希已回传（真实数据指纹）
    assert result["data_version_hash"]


def test_unknown_data_source_raises(tmp_path):
    """未知 data_source 必须抛错。"""
    with pytest.raises(ValueError):
        run_min_kernel(data_source="bogus", verbose=False)


def test_default_multi_source_is_six():
    """DEFAULT_MULTI_SOURCE 固定为六源（价量基准 + 4 辅助），不可缩。"""
    assert DEFAULT_MULTI_SOURCE["base"] == "tencent_price"
    assert DEFAULT_MULTI_SOURCE["aux"] == [
        "baostock_valuation",
        "ftshare_valuation",
        "baostock_fundamental_pit",
        "ftshare_capital_flow",
    ]

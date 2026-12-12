"""特征缓存测试。"""
import pytest
import numpy as np
from quant_swarm.core.data import generate_synthetic_data
from quant_swarm.core.backtest import PanelBuilder
from quant_swarm.core.features import FeatureBuilder, FeatureCache
from quant_swarm.core.event_log import SqliteEventLog


def _make_panel():
    df = generate_synthetic_data(300, 20, seed=42)
    return PanelBuilder().build(df)


def test_cache_miss_then_hit(tmp_event_log, tmp_path):
    """首次 miss，二次 hit。"""
    panel = _make_panel()
    cache = FeatureCache(event_log=tmp_event_log, cache_dir=str(tmp_path / "cache"))
    builder = FeatureBuilder(panel, cache=cache)

    # 首次：miss
    fp1 = builder.build_with_cache(["skewness_20"])
    assert "skewness_20" in fp1.features

    # 二次：hit
    fp2 = builder.build_with_cache(["skewness_20"])
    assert np.array_equal(fp1.features["skewness_20"],
                          fp2.features["skewness_20"], equal_nan=True)


def test_cache_invalidation_on_panel_change(tmp_event_log, tmp_path):
    """面板变化时缓存失效。"""
    panel1 = _make_panel()
    cache = FeatureCache(event_log=tmp_event_log, cache_dir=str(tmp_path / "cache"))
    builder1 = FeatureBuilder(panel1, cache=cache)
    builder1.build_with_cache(["amihud"])

    # 新面板（更少天数）——哈希变化，缓存失效
    panel2 = panel1.slice(0, 200)
    builder2 = FeatureBuilder(panel2, cache=cache)
    fp = builder2.build_with_cache(["amihud"])
    assert "amihud" in fp.features


def test_cache_clear(tmp_event_log, tmp_path):
    """清空缓存。"""
    panel = _make_panel()
    cache = FeatureCache(event_log=tmp_event_log, cache_dir=str(tmp_path / "cache"))
    builder = FeatureBuilder(panel, cache=cache)
    builder.build_with_cache(["skewness_20", "amihud"])
    n_cleared = cache.clear()
    assert n_cleared >= 2
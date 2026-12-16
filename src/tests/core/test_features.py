"""特征工程测试。"""
import pytest
import numpy as np
from qdata import generate_synthetic_data
from qdata import PanelBuilder
from qkernel.features.library import FEATURE_LIBRARY, FEATURE_NAMES, FeatureSpec
from qkernel.features.builder import FeatureBuilder, FeaturePanel
from qkernel.features.registry import FeatureRegistry
from qledger.event_log import SqliteEventLog


def _make_panel():
    df = generate_synthetic_data(300, 20, seed=42)
    return PanelBuilder().build(df)


def test_feature_library_complete():
    assert len(FEATURE_LIBRARY) >= 9
    assert "skewness_20" in FEATURE_NAMES
    assert "amihud" in FEATURE_NAMES
    assert "oib_proxy" in FEATURE_NAMES


def test_feature_builder_single():
    panel = _make_panel()
    builder = FeatureBuilder(panel)
    fp = builder.build(["skewness_20"])
    assert "skewness_20" in fp.features
    assert fp.features["skewness_20"].shape == (300, 20)


def test_feature_builder_all():
    panel = _make_panel()
    builder = FeatureBuilder(panel)
    fp = builder.build_all()
    # build_all 返回"数据支持的子集"——合成数据只有价量+PE 字段，
    # 依赖估值/财报/资金流新字段的特征会被跳过。
    assert len(fp.features) <= len(FEATURE_LIBRARY)
    # 所有旧价量特征都在
    for name in ("skewness_20", "amihud", "oib_proxy", "ema_20"):
        assert name in fp.features


def test_feature_builder_caching():
    panel = _make_panel()
    builder = FeatureBuilder(panel)
    fp1 = builder.build(["amihud"])
    fp2 = builder.build(["amihud"])
    assert np.array_equal(fp1.features["amihud"], fp2.features["amihud"])


def test_feature_builder_unknown():
    panel = _make_panel()
    builder = FeatureBuilder(panel)
    with pytest.raises(ValueError):
        builder.build(["unknown_feature"])


def test_feature_registry_register(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    registry = FeatureRegistry(log)
    spec = FeatureSpec(
        name="custom_feature",
        feature_type="custom",
        input_fields=("returns",),
        compute_fn=lambda panel: panel["returns"] * 2,
        description="自定义特征",
    )
    reg = registry.register(spec, approved_by="test")
    assert reg.feature_name == "custom_feature"
    assert registry.get("custom_feature") == spec


def test_feature_registry_no_overwrite_builtin(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    registry = FeatureRegistry(log)
    spec = FeatureSpec(
        name="skewness_20",
        feature_type="custom",
        input_fields=("returns",),
        compute_fn=lambda p: p["returns"],
        description="试图覆盖内置特征",
    )
    with pytest.raises(ValueError):
        registry.register(spec, approved_by="test")
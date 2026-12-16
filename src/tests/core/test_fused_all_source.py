"""全量口径数据入口守卫（Q115）。

生产装配（qops.composition_root）默认读 fused_all（全市场），函数级
load_fused_panel 默认仍 fused（30 只）保持既有测试/重放零行为变更。
本批覆盖：
1. source_id 切换：同一 root 下 fused / fused_all 两份分区各自独立指纹、
   各自读对应源，跨源不串；
2. 默认 source_id=fused（零行为变更）；
3. builder_version 跨源隔离：传 fused 版本读 fused_all 抛 DataChangedError；
4. 生产默认解析：_source_id/_builder_version 默认 fused_all；
5. 负向：不存在的 source_id 目录硬失败，不静默回退。
"""
from __future__ import annotations

import pytest

from qdata import (
    DataLayout, IngestPipeline, SyntheticDataConfig, SyntheticDataGenerator,
    compute_fused_fingerprint, load_fused_panel,
    FUSED_PANEL_BUILDER_VERSION, FUSED_ALL_PANEL_BUILDER_VERSION,
    _PRODUCTION_SOURCE_ID,
)
from qpanel import DataChangedError, ResearchMode

WIN = ("2018-01-01", "2018-06-30")


def _ingest(layout, event_log, source_id, n_assets, seed):
    df = SyntheticDataGenerator(
        SyntheticDataConfig(n_days=180, n_assets=n_assets, seed=seed)
    ).generate()
    IngestPipeline(layout, event_log=event_log).ingest_dataframe(
        df, source_id=source_id,
    )


def _load(tmp_path, tmp_event_log, source_id, **kw):
    return load_fused_panel(
        str(tmp_path), start_date=WIN[0], end_date=WIN[1],
        mode=ResearchMode.FORMAL, source_id=source_id, **kw,
    )


def test_source_switch_reads_own_partitions(tmp_path, tmp_event_log):
    """同一 root 下两份源，各读各的：fused=10 只，fused_all=15 只。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    _ingest(layout, tmp_event_log, "fused", n_assets=10, seed=11)
    _ingest(layout, tmp_event_log, "fused_all", n_assets=15, seed=12)

    p_fused = _load(tmp_path, tmp_event_log, "fused")
    p_all = _load(tmp_path, tmp_event_log, "fused_all")
    assert p_fused.shape()[1] == 10
    assert p_all.shape()[1] == 15
    # 指纹各自独立（不同源数据不同）
    assert p_fused.artifact_id != p_all.artifact_id


def test_default_source_is_fused(tmp_path, tmp_event_log):
    """零行为变更：不传 source_id 仍读 fused。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    _ingest(layout, tmp_event_log, "fused", n_assets=10, seed=11)
    _ingest(layout, tmp_event_log, "fused_all", n_assets=15, seed=12)

    default = _load(tmp_path, tmp_event_log, "fused")  # 显式
    implicit = load_fused_panel(
        str(tmp_path), start_date=WIN[0], end_date=WIN[1],
        mode=ResearchMode.FORMAL,
    )  # 不传 source_id → 默认 fused
    assert implicit.shape() == default.shape()
    assert implicit.artifact_id == default.artifact_id


def test_builder_version_is_source_scoped(tmp_path, tmp_event_log):
    """跨源 builder_version 隔离：fused 版本读 fused_all 抛 DataChangedError。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    _ingest(layout, tmp_event_log, "fused_all", n_assets=15, seed=12)

    with pytest.raises(DataChangedError):
        _load(tmp_path, tmp_event_log, "fused_all",
              builder_version=FUSED_PANEL_BUILDER_VERSION)
    # 正确版本通过
    p = _load(tmp_path, tmp_event_log, "fused_all",
              builder_version=FUSED_ALL_PANEL_BUILDER_VERSION)
    assert p.shape()[1] == 15


def test_fingerprint_follows_source_dir(tmp_path, tmp_event_log):
    """指纹按源目录计算：fused_all 指纹 == 直接对其目录算的结果。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    _ingest(layout, tmp_event_log, "fused_all", n_assets=15, seed=12)

    p = _load(tmp_path, tmp_event_log, "fused_all")
    direct = compute_fused_fingerprint(
        layout.source_parquet_dir("fused_all"), *WIN,
    )
    assert p.artifact_id == direct


def test_production_default_resolves_fused_all():
    """生产装配默认解析为 fused_all + 对应 builder_version。"""
    from qops.composition_root import _source_id, _builder_version

    class Args:
        source_id = _PRODUCTION_SOURCE_ID
        builder_version = None

    assert _source_id(Args()) == "fused_all"
    assert _builder_version(Args()) == FUSED_ALL_PANEL_BUILDER_VERSION


def test_missing_source_dir_hard_fails(tmp_path, tmp_event_log):
    """负向：不存在的 source_id 目录硬失败，不静默回退合成。"""
    DataLayout(str(tmp_path)).ensure_dirs()
    with pytest.raises(Exception):
        _load(tmp_path, tmp_event_log, "nonexistent_source")

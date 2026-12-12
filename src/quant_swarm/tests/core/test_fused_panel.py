"""A′ 薄适配 + 窗口指纹的可失败断言（Q6/Q7/Q8/Q11/Q27/Q32/Q35/Q38/Q39）。

纪律：断言先于实现、含负向对照。所有 fixture 用 IngestPipeline 把合成数据
写进 layout 的 fused 分区（含 _SUCCESS），再走 load_fused_panel——与真实
主链路同构，不依赖产物层。

覆盖：
- 指纹 stability / 窗口隔离 / 每日新增不误报 / 窗口内改写检出；
- load_fused_panel 身份派生（artifact_id=指纹）、provenance 由 mode 派生；
- 负向：版本不符抛 DataChangedError、builder 变更抛错、过滤口径基线不符
  抛错、窗口 None 拒收、无 _SUCCESS 分区拒收；不传过滤基线保持旧行为；
- DataChangedError payload 与并发只发一次声明的兼容（Q40 不回归）。
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from quant_ingest import (
    DataLayout, IngestPipeline, SyntheticDataConfig, SyntheticDataGenerator,
    compute_fused_fingerprint, compute_filter_fingerprint, load_fused_panel,
    FUSED_PANEL_BUILDER_VERSION,
)
from quant_panel import DataChangedError, Provenance, ResearchMode


WIN = ("2018-01-01", "2018-06-30")


def _fused_layout(tmp_path, tmp_event_log,
                  start="2018-01-01", end="2018-06-30"):
    """把合成数据 ingest 到 fused 分区；返回 layout 与其 fused 目录。"""
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = SyntheticDataGenerator(
        SyntheticDataConfig(n_days=180, n_assets=10, seed=11)
    ).generate()
    IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(
        df, source_id="fused",
    )
    return layout, layout.source_parquet_dir("fused")


# ----------------------------------------------------------------------
# 指纹：稳定性 / 窗口隔离 / 每日新增 / 窗口内改写
# ----------------------------------------------------------------------
def test_fingerprint_is_stable(tmp_path, tmp_event_log):
    _, fused = _fused_layout(tmp_path, tmp_event_log)
    a = compute_fused_fingerprint(fused, *WIN)
    b = compute_fused_fingerprint(fused, *WIN)
    assert a == b and len(a) == 64


def test_fingerprint_window_isolation(tmp_path, tmp_event_log):
    """不同窗口指纹不同（窗口是身份的一部分，Q35）。"""
    _, fused = _fused_layout(tmp_path, tmp_event_log)
    full = compute_fused_fingerprint(fused, "2018-01-01", "2018-06-30")
    half = compute_fused_fingerprint(fused, "2018-01-01", "2018-03-31")
    assert full != half


def test_daily_append_outside_window_does_not_change_fingerprint(
        tmp_path, tmp_event_log):
    """Q8 设计目的：窗口外新增分区不改窗口内指纹 → 重放不误报。"""
    layout, fused = _fused_layout(tmp_path, tmp_event_log)
    before = compute_fused_fingerprint(fused, *WIN)
    # 在窗口外加一个新日期分区（2019-01-01），窗口仍是 2018 上半年
    extra = SyntheticDataGenerator(
        SyntheticDataConfig(n_days=120, n_assets=10, seed=12,
                            start_date="2020-01-01")
    ).generate()
    IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(
        extra, source_id="fused_extra",
    )
    # 把窗口外的分区（2020 年起，模拟每日新增）复制到 fused（不动旧分区）
    src = layout.source_parquet_dir("fused_extra")
    n_copied = 0
    for d in src.glob("date=*"):
        date_str = d.name.split("=", 1)[1]
        if date_str > WIN[1]:  # 只搬窗口外新分区
            shutil.copytree(d, fused / d.name, dirs_exist_ok=True)
            n_copied += 1
    assert n_copied > 0, "应有窗口外新分区被复制"
    after = compute_fused_fingerprint(fused, *WIN)
    assert after == before


def _rewrite_partition_checksum(part: Path) -> None:
    """模拟历史改写：通过提交纪律重写分区的 _SUCCESS checksum。

    真实改写走提交器（parquet 与 _SUCCESS 一同更新）；这里只改 checksum
    字段即可触发指纹变化，且不破坏 parquet 可读性——正是 Q11 的判据对象。
    """
    marker = part / "_SUCCESS"
    data = json.loads(marker.read_text(encoding="utf-8"))
    hit = False
    for f in data.get("files", []):
        if f.get("partition") == part.name:
            f["checksum"] = hashlib.sha256(
                (f["checksum"] + "rewritten").encode()
            ).hexdigest()
            hit = True
    assert hit, f"{part.name} 无本分区 checksum 条目"
    marker.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")


def test_in_window_rewrite_changes_fingerprint(tmp_path, tmp_event_log):
    """Q11 判据：窗口内历史分区 checksum 变 → 指纹变 → 检出。"""
    _, fused = _fused_layout(tmp_path, tmp_event_log)
    before = compute_fused_fingerprint(fused, *WIN)
    part = sorted(fused.glob("date=*"))[0]
    _rewrite_partition_checksum(part)
    after = compute_fused_fingerprint(fused, *WIN)
    assert after != before


def test_empty_window_is_stable(tmp_path, tmp_event_log):
    _, fused = _fused_layout(tmp_path, tmp_event_log)
    a = compute_fused_fingerprint(fused, "2000-01-01", "2000-01-02")
    assert a == hashlib.sha256(
        json.dumps([], sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


# ----------------------------------------------------------------------
# load_fused_panel：身份派生 / provenance / 过滤
# ----------------------------------------------------------------------
def _panel(tmp_path, tmp_event_log, **kw):
    layout, _ = _fused_layout(tmp_path, tmp_event_log)
    defaults = dict(start_date=WIN[0], end_date=WIN[1],
                    mode=ResearchMode.FORMAL)
    defaults.update(kw)
    return layout, load_fused_panel(str(tmp_path), **defaults)


def test_panel_artifact_id_is_fused_fingerprint(tmp_path, tmp_event_log):
    layout, fused = _fused_layout(tmp_path, tmp_event_log)
    panel = load_fused_panel(
        str(tmp_path), start_date=WIN[0], end_date=WIN[1],
        mode=ResearchMode.FORMAL,
    )
    assert panel.artifact_id == compute_fused_fingerprint(fused, *WIN)


def test_filter_baseline_replay_rejects_different_filters(
        tmp_path, tmp_event_log):
    """Q39 裁决（2026-12-13）：重放校验消费过滤口径。

    数据指纹仍只覆盖窗口内 fused 分区 checksum（Q32），同窗不同过滤数据
    指纹同值；但重放声明过滤口径基线后，drop_st / universe 不符必须抛
    DataChangedError，不能当作同一次重放。声明层同时保留区分能力。
    """
    from quant_swarm.core.run_identity import RunIdentity

    _, fused = _fused_layout(tmp_path, tmp_event_log)
    kwargs = dict(start_date=WIN[0], end_date=WIN[1],
                  mode=ResearchMode.FORMAL)
    fp = compute_fused_fingerprint(fused, *WIN)
    baseline = compute_filter_fingerprint(True, "")

    # ① 数据指纹层：同窗不同过滤必然同值（Q32 口径不变）
    with_filter = load_fused_panel(str(tmp_path), drop_st=True, **kwargs)
    without_filter = load_fused_panel(str(tmp_path), drop_st=False, **kwargs)
    assert with_filter.artifact_id == fp
    assert without_filter.artifact_id == fp

    # ② 负向对照：不传基线时保持旧行为（不因过滤口径不同而拦截）
    assert load_fused_panel(str(tmp_path), drop_st=False, **kwargs).artifact_id == fp

    # ③ 重放基线一致 → 通过
    assert load_fused_panel(
        str(tmp_path), drop_st=True,
        expected_filter_fingerprint=baseline, **kwargs,
    ).artifact_id == fp

    # ④ drop_st 基线不符 → 抛错
    with pytest.raises(DataChangedError, match="过滤口径已变更"):
        load_fused_panel(
            str(tmp_path), drop_st=False,
            expected_filter_fingerprint=baseline, **kwargs,
        )

    # ⑤ universe 口径不符 → 抛错
    with pytest.raises(DataChangedError, match="过滤口径已变更"):
        load_fused_panel(
            str(tmp_path), drop_st=True, universe_label="pool_A",
            expected_filter_fingerprint=baseline, **kwargs,
        )

    # ⑥ 声明层仍可区分（组合根把本次口径填进同一声明）
    common = dict(mode=ResearchMode.FORMAL, window_start=WIN[0],
                  window_end=WIN[1], data_fingerprint=fp)
    a = RunIdentity.create(drop_st=True, **common)
    b = RunIdentity.create(drop_st=False, **common)
    assert a.identity_fingerprint() != b.identity_fingerprint()


def test_panel_provenance_from_mode(tmp_path, tmp_event_log):
    _, formal = _panel(tmp_path, tmp_event_log, mode=ResearchMode.FORMAL)
    _, explor = _panel(tmp_path / "ex", tmp_event_log,
                       mode=ResearchMode.EXPLORATORY)
    assert formal.provenance is Provenance.PUBLISHED
    assert explor.provenance is Provenance.EXPLORATORY


def test_replay_same_fingerprint_succeeds(tmp_path, tmp_event_log):
    layout, fused = _fused_layout(tmp_path, tmp_event_log)
    fp = compute_fused_fingerprint(fused, *WIN)
    panel = load_fused_panel(
        str(tmp_path), start_date=WIN[0], end_date=WIN[1],
        version_hash=fp, builder_version=FUSED_PANEL_BUILDER_VERSION,
        mode=ResearchMode.FORMAL,
    )
    assert panel.artifact_id == fp


def test_rewritten_history_raises_data_changed(tmp_path, tmp_event_log):
    layout, fused = _fused_layout(tmp_path, tmp_event_log)
    fp = compute_fused_fingerprint(fused, *WIN)
    part = sorted(fused.glob("date=*"))[0]
    _rewrite_partition_checksum(part)
    with pytest.raises(DataChangedError) as ei:
        load_fused_panel(
            str(tmp_path), start_date=WIN[0], end_date=WIN[1],
            version_hash=fp, mode=ResearchMode.FORMAL,
        )
    assert ei.value.expected_fingerprint == fp
    assert ei.value.actual_fingerprint != fp
    assert tuple(ei.value.window) == WIN


def test_builder_version_change_raises_data_changed(tmp_path, tmp_event_log):
    """Q27：数据没变但 builder 变了也报错。"""
    _fused_layout(tmp_path, tmp_event_log)
    with pytest.raises(DataChangedError, match="构建器版本已变更"):
        load_fused_panel(
            str(tmp_path), start_date=WIN[0], end_date=WIN[1],
            builder_version="old-builder-x", mode=ResearchMode.FORMAL,
        )


def test_window_is_required(tmp_path, tmp_event_log):
    """Q35：窗口必填拒 None。"""
    _fused_layout(tmp_path, tmp_event_log)
    with pytest.raises(ValueError, match="窗口必填"):
        load_fused_panel(str(tmp_path), start_date="", end_date=WIN[1],
                         mode=ResearchMode.FORMAL)
    with pytest.raises(ValueError, match="窗口必填"):
        compute_fused_fingerprint(str(tmp_path), "", WIN[1])


def test_mode_must_be_enum(tmp_path, tmp_event_log):
    """负向：裸串 mode 拒收（Q17 不静默切模式）。"""
    _fused_layout(tmp_path, tmp_event_log)
    with pytest.raises(Exception):
        load_fused_panel(str(tmp_path), start_date=WIN[0], end_date=WIN[1],
                         mode="formal")


def test_missing_success_marker_rejected(tmp_path, tmp_event_log):
    """负向：分区缺 _SUCCESS → 拒绝参与指纹（数据未完整提交）。"""
    _, fused = _fused_layout(tmp_path, tmp_event_log)
    part = sorted(fused.glob("date=*"))[0]
    (part / "_SUCCESS").unlink()
    with pytest.raises(ValueError, match="_SUCCESS"):
        compute_fused_fingerprint(fused, *WIN)

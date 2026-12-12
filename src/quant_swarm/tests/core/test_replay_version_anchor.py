"""Q15/Q16：重放可核验数据版本（2026-12-12，可失败断言 + 负向对照）。

Q15: data_version_hash 从 panel.artifact_id 派生，裸 Panel 不得伪造。
Q16: 构建期日期窗口进 caliber → 进产物 version 身份，钉窗口可复现同一版本。
"""
import numpy as np
import pytest

from quant_ingest import (
    DataLayout, ParquetArtifactStore, build_panel_artifact,
    generate_synthetic_data,
)
from quant_swarm.orchestration.orchestrator import resolve_data_version_hash


# ----------------------------------------------------------------------
# Q15：resolve_data_version_hash 纯函数
# ----------------------------------------------------------------------
def test_q15_derives_hash_from_artifact_id():
    """正向：有产物身份 → 返回 artifact_id（非空、与 RESEARCH_MODE_ENTERED 同源）。"""
    from quant_panel import Panel
    panel = Panel(
        fields={"returns": np.ones((2, 2))}, dates=["a", "b"], assets=["x", "y"],
        contract_hash="c", artifact_id="v-abc123def456",
    )
    assert resolve_data_version_hash({"panel": panel}) == "v-abc123def456"


def test_q15_explicit_injection_wins():
    """外部显式注入非空值优先（兼容契约白名单覆盖语义）。"""
    from quant_panel import Panel
    panel = Panel(
        fields={}, dates=[], assets=[], contract_hash="c",
        artifact_id="v-derived",
    )
    assert resolve_data_version_hash({
        "panel": panel,
        "data_version_hash": "v-explicit",
    }) == "v-explicit"


def test_q15_bare_panel_never_fakes_hash():
    """负向对照：裸 Panel（无 artifact_id）→ 空串，绝不伪造有效 hash。"""
    from quant_panel import Panel
    panel = Panel(fields={}, dates=[], assets=[], contract_hash="c")
    assert panel.artifact_id == ""
    assert resolve_data_version_hash({"panel": panel}) == ""


def test_q15_blank_explicit_does_not_mask_artifact():
    """负向对照：显式注入空串/空白不得掩盖真实产物身份。"""
    from quant_panel import Panel
    panel = Panel(
        fields={}, dates=[], assets=[], contract_hash="c",
        artifact_id="v-real",
    )
    assert resolve_data_version_hash({
        "panel": panel, "data_version_hash": "   ",
    }) == "v-real"


def test_q15_missing_panel_is_empty():
    """负向对照：ctx 无 panel → 空串，不抛错也不伪造。"""
    assert resolve_data_version_hash({}) == ""


# ----------------------------------------------------------------------
# Q16：日期窗口进 caliber → 进产物 version 身份
# ----------------------------------------------------------------------
def _store(tmp_path, tmp_event_log):
    return ParquetArtifactStore(DataLayout(str(tmp_path)),
                                event_log=tmp_event_log)


def _ingest_source(tmp_path, tmp_event_log):
    from quant_ingest import IngestPipeline
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(120, 12, seed=3)
    IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(
        df, source_id="price")
    return layout


def test_q16_window_enters_caliber_and_version(tmp_path, tmp_event_log):
    """正向：显式日期窗口进 caliber，并改变 version 身份。"""
    layout = _ingest_source(tmp_path, tmp_event_log)
    store = ParquetArtifactStore(layout, event_log=tmp_event_log)

    full = build_panel_artifact(store, name="panel_win", base_source_id="price")
    windowed = build_panel_artifact(
        store, name="panel_win", base_source_id="price",
        start_date="2018-01-01", end_date="2018-06-30",
    )

    # caliber 记录窗口 → 身份反映"哪个窗口"，可核验
    full_caliber = dict(full.caliber)
    assert "window_start" not in full_caliber
    windowed_caliber = dict(windowed.caliber)
    assert windowed_caliber["window_start"] == "2018-01-01"
    assert windowed_caliber["window_end"] == "2018-06-30"
    # 窗口不同 → version 不同（身份包含窗口）
    assert windowed.version != full.version


def test_q16_no_window_keeps_legacy_caliber(tmp_path, tmp_event_log):
    """负向对照：不传窗口时 caliber 不含 window_* 键（历史产物 version 不变）。"""
    layout = _ingest_source(tmp_path, tmp_event_log)
    store = ParquetArtifactStore(layout, event_log=tmp_event_log)
    full = build_panel_artifact(store, name="panel_nowin", base_source_id="price")
    caliber = dict(full.caliber)
    assert "window_start" not in caliber
    assert "window_end" not in caliber


def test_q16_same_window_rebuild_hits_write_once(tmp_path, tmp_event_log):
    """重放可核验：同版本重复物化 → ArtifactImmutable（证明算出同一份）。"""
    from quant_panel import ArtifactImmutable
    layout = _ingest_source(tmp_path, tmp_event_log)
    store = ParquetArtifactStore(layout, event_log=tmp_event_log)
    build_panel_artifact(
        store, name="panel_replay", base_source_id="price",
        start_date="2018-01-01", end_date="2018-06-30",
    )
    with pytest.raises(ArtifactImmutable):
        build_panel_artifact(
            store, name="panel_replay", base_source_id="price",
            start_date="2018-01-01", end_date="2018-06-30",
        )


def test_q16_composition_root_wires_window_args():
    """接线断言：组合根确实把 CLI 日期参数透传给 build（防止加了参数忘传）。"""
    from pathlib import Path
    root = Path(__file__).resolve().parents[4]
    src = (root / "scripts" / "run_research.py").read_text(encoding="utf-8")
    assert '"--start-date"' in src and '"--end-date"' in src
    assert "start_date=args.start_date" in src
    assert "end_date=args.end_date" in src

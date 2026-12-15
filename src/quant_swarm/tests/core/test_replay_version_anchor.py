"""Q15/Q16（A′ 重述）：重放可核验数据版本锚点（可失败断言 + 负向对照）。

Q15: data_version_hash 从 panel.artifact_id 派生，裸 Panel 不得伪造。
     A′ 下 artifact_id = fused 窗口指纹（Q32/Q36），纯函数语义不变。
Q16: A′ 用窗口指纹替代产物 caliber/version——同窗指纹相同则可重放，
     窗口内改写指纹变 → DataChangedError；每日新增/窗口外改写不误报。
"""
import numpy as np
import pytest

from quant_ingest import (
    DataLayout, IngestPipeline, SyntheticDataConfig, SyntheticDataGenerator,
    compute_fused_fingerprint, load_fused_panel,
)
from quant_panel import DataChangedError, ResearchMode
from quant_swarm.orchestration.orchestrator import resolve_data_version_hash

WIN = ("2018-01-01", "2018-06-30")


# ----------------------------------------------------------------------
# Q15：resolve_data_version_hash 纯函数（A′ 下语义不变）
# ----------------------------------------------------------------------
def test_q15_derives_hash_from_artifact_id():
    """正向：有身份 → 返回 artifact_id（A′ 下是 fused 指纹，同源）。"""
    from quant_panel import Panel
    panel = Panel(
        fields={"returns": np.ones((2, 2))}, dates=["a", "b"], assets=["x", "y"],
        contract_hash="c", artifact_id="a" * 64,
    )
    assert resolve_data_version_hash({"panel": panel}) == "a" * 64


def test_q15_explicit_injection_wins():
    """外部显式注入非空值优先（兼容契约白名单覆盖语义）。"""
    from quant_panel import Panel
    panel = Panel(
        fields={}, dates=[], assets=[], contract_hash="c",
        artifact_id="v-derived",
    )
    assert resolve_data_version_hash({
        "panel": panel, "data_version_hash": "v-explicit",
    }) == "v-explicit"


def test_q15_bare_panel_never_fakes_hash():
    """负向对照：裸 Panel（无 artifact_id）→ 空串，绝不伪造有效 hash。"""
    from quant_panel import Panel
    panel = Panel(fields={}, dates=[], assets=[], contract_hash="c")
    assert panel.artifact_id == ""
    assert resolve_data_version_hash({"panel": panel}) == ""


def test_q15_blank_explicit_does_not_mask_artifact():
    """负向对照：显式注入空串/空白不得掩盖真实身份。"""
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
# Q16（A′）：窗口指纹锚点 + DataChangedError
# ----------------------------------------------------------------------
def _fused_layout(tmp_path, tmp_event_log):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = SyntheticDataGenerator(
        SyntheticDataConfig(n_days=180, n_assets=10, seed=3)
    ).generate()
    IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(
        df, source_id="fused")
    return layout, layout.source_parquet_dir("fused")


def test_q16_window_fingerprint_is_replay_anchor(tmp_path, tmp_event_log):
    """同窗指纹相同 → 可重放；面板身份即该指纹（Q32/Q36）。"""
    layout, fused = _fused_layout(tmp_path, tmp_event_log)
    fp = compute_fused_fingerprint(fused, *WIN)
    panel = load_fused_panel(
        str(tmp_path), start_date=WIN[0], end_date=WIN[1],
        version_hash=fp, builder_version="fused-panel-1",
        mode=ResearchMode.FORMAL,
    )
    assert panel.artifact_id == fp
    # data_version_hash 从该身份派生（Q15 纯函数）
    assert resolve_data_version_hash({"panel": panel}) == fp


def test_q16_different_window_different_fingerprint(tmp_path, tmp_event_log):
    """窗口不同 → 指纹不同（Q35：窗口是身份的一部分）。"""
    _, fused = _fused_layout(tmp_path, tmp_event_log)
    full = compute_fused_fingerprint(fused, *WIN)
    half = compute_fused_fingerprint(fused, "2018-01-01", "2018-03-31")
    assert full != half


def test_q16_rewritten_history_raises(tmp_path, tmp_event_log):
    """负向：窗口内历史 checksum 变 → 重放抛 DataChangedError（Q7/Q11）。"""
    import hashlib
    import json
    layout, fused = _fused_layout(tmp_path, tmp_event_log)
    fp = compute_fused_fingerprint(fused, *WIN)
    part = sorted(fused.glob("date=*"))[0]
    marker = part / "_SUCCESS"
    d = json.loads(marker.read_text(encoding="utf-8"))
    for f in d["files"]:
        if f.get("partition") == part.name:
            f["checksum"] = hashlib.sha256(b"rewritten").hexdigest()
    marker.write_text(json.dumps(d, sort_keys=True), encoding="utf-8")
    with pytest.raises(DataChangedError):
        load_fused_panel(str(tmp_path), start_date=WIN[0], end_date=WIN[1],
                         version_hash=fp, mode=ResearchMode.FORMAL)


def test_q16_composition_root_wires_window_args():
    """接线断言：链 B 组合根把 CLI 窗口参数透传给薄适配 + 身份声明（Q35）。

    链 A（run_research.py）已删除，本断言迁移到链 B 组合根；Q91 起真相源为
    `qops.composition_root`（脚本入口为 shim）：窗口仍须进 RunIdentity
    （RESEARCH_MODE_ENTERED），不得只进 load_fused_panel。
    """
    from pathlib import Path
    root = Path(__file__).resolve().parents[4]
    src = (root / "src" / "qops" / "composition_root.py").read_text(encoding="utf-8")
    assert '"--start-date"' in src and '"--end-date"' in src
    assert "load_fused_panel(" in src
    assert "start_date=args.start_date" in src
    assert "end_date=args.end_date" in src
    assert "window_start=window[0]" in src  # 身份声明补存窗口（Q35）
    assert "enter_research_mode(" in src and "RunIdentity.create(" in src

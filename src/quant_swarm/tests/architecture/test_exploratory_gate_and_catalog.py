"""双态门控断言（设计稿 §11，A′ 重述）：探索态计数守卫。

A′ 已删除产物层与 ArtifactCatalog（阶段 3）：provenance 改由运行参数 mode
派生（Q39②），无产物版本身份、无 catalog 回收。原 C8–C12（版本身份 / catalog
枚举 / 回收计划 / dry_run）随产物层删除而作废，不在本文件保留。

保留的门控不变量（C1–C7）：研究入口显式声明模式、FORMAL 拒探索态、匿名面板
硬拒、探索态不计入 N、绑定门控不可覆盖、未知 trial mode 硬拒、探索态不得
建基线 / 晋升。这些与数据载体无关，A′ 下必须继续成立。

本文件位于 tests/（组合根），允许同时接触生产侧与研究侧。
"""
import ast
import inspect
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "src"
PRODUCTION_DIR = SRC / "quant_ingest"


# --------------------------------------------------------------------------
# 组合根工具
# --------------------------------------------------------------------------
def _fused_panel(tmp_path, event_log, mode):
    """合成数据 ingest 到 fused → 薄适配 Panel（provenance 由 mode 派生）。"""
    from quant_ingest import (
        DataLayout, IngestPipeline, SyntheticDataConfig,
        SyntheticDataGenerator, load_fused_panel,
    )
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = SyntheticDataGenerator(
        SyntheticDataConfig(n_days=120, n_assets=10, seed=7)
    ).generate()
    IngestPipeline(layout, event_log=event_log).ingest_dataframe(
        df, source_id="fused")
    return load_fused_panel(
        str(tmp_path), start_date="2018-01-01", end_date="2018-06-30",
        mode=mode,
    )


def _entries():
    from quant_swarm.orchestration import (
        run_min_kernel, run_shadow, run_ablation, run_full,
    )
    return (run_min_kernel, run_shadow, run_ablation, run_full)


def _imported_modules(source: str) -> set:
    tree = ast.parse(source)
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                continue
            mods.add(node.module)
    return mods


# --------------------------------------------------------------------------
# C1：研究入口必须显式声明模式（无默认、无裸字符串）
# --------------------------------------------------------------------------
def test_research_entries_require_explicit_mode(tmp_path, tmp_event_log):
    from quant_panel import ResearchMode, ResearchModeViolation
    from quant_swarm.orchestration import run_min_kernel

    for fn in _entries():
        param = inspect.signature(fn).parameters["mode"]
        assert param.kind is inspect.Parameter.KEYWORD_ONLY
        assert param.default is inspect.Parameter.empty

    panel = _fused_panel(tmp_path, tmp_event_log, ResearchMode.FORMAL)
    with pytest.raises(TypeError):
        run_min_kernel(panel, verbose=False, event_log=tmp_event_log)
    with pytest.raises(ResearchModeViolation):
        run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                       mode="formal")
    assert ResearchMode.FORMAL.value == "formal"


# --------------------------------------------------------------------------
# C2：FORMAL 拒探索态面板；EXPLORATORY 放行
# --------------------------------------------------------------------------
def test_formal_rejects_exploratory_panel_but_exploratory_runs(
        tmp_path, tmp_event_log):
    from quant_panel import ExploratoryArtifactError, ResearchMode
    from quant_swarm.orchestration import run_min_kernel

    panel = _fused_panel(tmp_path, tmp_event_log, ResearchMode.EXPLORATORY)
    with pytest.raises(ExploratoryArtifactError):
        run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                       mode=ResearchMode.FORMAL)
    result = run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                            mode=ResearchMode.EXPLORATORY)
    assert result["artifact_id"] == panel.artifact_id


# --------------------------------------------------------------------------
# C3：无身份的面板在任何通道都硬拒
# --------------------------------------------------------------------------
def test_anonymous_panel_rejected_in_both_modes(tmp_event_log):
    from quant_panel import AnonymousPanelError, Panel, ResearchMode
    from quant_swarm.orchestration import run_min_kernel

    panel = Panel(fields={}, dates=[], assets=[], contract_hash="c",
                  artifact_id="")
    for mode in (ResearchMode.FORMAL, ResearchMode.EXPLORATORY):
        with pytest.raises(AnonymousPanelError):
            run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                           mode=mode)


# --------------------------------------------------------------------------
# C4 / C5：探索态运行的试验不得计入 N；绑定后不得被覆盖
# --------------------------------------------------------------------------
def test_exploratory_run_trials_never_count_in_n(tmp_path, tmp_event_log):
    from quant_panel import ResearchMode
    from quant_swarm.orchestration import run_min_kernel

    panel = _fused_panel(tmp_path, tmp_event_log, ResearchMode.EXPLORATORY)
    result = run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                            mode=ResearchMode.EXPLORATORY)
    rec = result["gov"].record_trial("b1", "h1", 0.5, 252)
    assert rec.mode == "exploratory"
    assert rec.counted_in_n is False
    assert result["gov"].get_trial_n("b1") == 0


def test_formal_run_trials_count_in_n(tmp_path, tmp_event_log):
    from quant_panel import ResearchMode
    from quant_swarm.orchestration import run_min_kernel

    panel = _fused_panel(tmp_path, tmp_event_log, ResearchMode.FORMAL)
    result = run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                            mode=ResearchMode.FORMAL)
    rec = result["gov"].record_trial("b1", "h1", 0.5, 252)
    assert rec.mode == "production"
    assert rec.counted_in_n is True
    assert result["gov"].get_trial_n("b1") == 1


def test_bound_exploratory_governance_rejects_production_mode(
        tmp_path, tmp_event_log):
    from quant_panel import ResearchMode, ResearchModeViolation
    from quant_swarm.orchestration import run_min_kernel

    panel = _fused_panel(tmp_path, tmp_event_log, ResearchMode.EXPLORATORY)
    result = run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                            mode=ResearchMode.EXPLORATORY)
    with pytest.raises(ResearchModeViolation):
        result["gov"].record_trial("b1", "h2", 0.5, 252, mode="production")


# --------------------------------------------------------------------------
# C6：未知 trial mode 硬拒
# --------------------------------------------------------------------------
def test_unknown_trial_mode_is_hard_failure(tmp_event_log):
    from quant_swarm.core.stats import ScreeningLevel, SearchBatchCounter
    from quant_swarm.core.stats.trial_counter import UnknownTrialModeError

    counter = SearchBatchCounter(event_log=tmp_event_log)
    with pytest.raises(UnknownTrialModeError):
        counter.record("b", "h", ScreeningLevel.BACKTESTED, mode="prodution")


# --------------------------------------------------------------------------
# C7：探索态不得建基线 / 晋升
# --------------------------------------------------------------------------
def test_exploratory_cannot_build_baseline_or_promote(tmp_path, tmp_event_log):
    from quant_panel import ResearchMode, ResearchModeViolation
    from quant_swarm.core.research_mode import assert_formal
    from quant_swarm.orchestration import run_ablation, run_full

    panel = _fused_panel(tmp_path, tmp_event_log, ResearchMode.FORMAL)

    with pytest.raises(ResearchModeViolation):
        run_ablation(panel, event_log=tmp_event_log,
                     mode=ResearchMode.EXPLORATORY)
    with pytest.raises(ResearchModeViolation):
        run_full(panel, event_log=tmp_event_log,
                 mode=ResearchMode.EXPLORATORY)
    assert assert_formal(ResearchMode.FORMAL, "消融") is None


# --------------------------------------------------------------------------
# C8（A′）：provenance 由 mode 派生、不进 fused 指纹
# --------------------------------------------------------------------------
def test_provenance_derived_from_mode_not_fingerprint(tmp_path, tmp_event_log):
    from quant_panel import Provenance, ResearchMode

    formal = _fused_panel(tmp_path / "f", tmp_event_log, ResearchMode.FORMAL)
    explor = _fused_panel(tmp_path / "e", tmp_event_log, ResearchMode.EXPLORATORY)
    # 两种 mode 的面板 provenance 不同；同一份 fused 数据指纹与 provenance
    # 无关（Q39）——两份数据相同则 artifact_id 相同
    assert formal.provenance is Provenance.PUBLISHED
    assert explor.provenance is Provenance.EXPLORATORY
    assert formal.artifact_id == explor.artifact_id


def test_negative_control_research_import_is_detected():
    assert _imported_modules("from quant_swarm.core.stats import X\n")
    assert _imported_modules("import polars as pl\n") == {"polars"}

"""阶段 3 断言（设计稿 §11）：探索态双态门控 + N 计数守卫 + 产物 catalog 与回收。

纪律：先写断言、必须先红，再写实现。断言编号 C1–C12 与
`docs/data_research_decoupling_design.md` §11.6 一一对应。

本文件位于 tests/（组合根），允许同时接触生产侧与研究侧。
"""
import ast
import inspect
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "src"
PRODUCTION_DIR = SRC / "quant_ingest"


# --------------------------------------------------------------------------
# 组合根工具
# --------------------------------------------------------------------------
def _long_df(n_days: int = 120, n_assets: int = 10):
    from quant_ingest import SyntheticDataGenerator, SyntheticDataConfig
    cfg = SyntheticDataConfig(n_days=n_days, n_assets=n_assets, seed=7)
    return SyntheticDataGenerator(cfg).generate()


def _store(tmp_path, event_log):
    from quant_ingest.artifact_store import ParquetArtifactStore
    from quant_ingest.layout import DataLayout
    return ParquetArtifactStore(DataLayout(str(tmp_path)),
                                event_log=event_log)


def _catalog(tmp_path, event_log):
    from quant_ingest.catalog import ArtifactCatalog
    from quant_ingest.layout import DataLayout
    return ArtifactCatalog(DataLayout(str(tmp_path)), event_log=event_log)


def _entries():
    from quant_swarm.orchestration import (
        run_min_kernel, run_shadow, run_ablation, run_full,
    )
    return (run_min_kernel, run_shadow, run_ablation, run_full)


def _future(days: int = 31) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days)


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
        assert param.kind is inspect.Parameter.KEYWORD_ONLY, (
            f"{fn.__name__} 的 mode 必须是 keyword-only"
        )
        assert param.default is inspect.Parameter.empty, (
            f"{fn.__name__} 的 mode 不得有默认值（缺声明即 TypeError）"
        )

    store = _store(tmp_path, tmp_event_log)
    art = store.write("p", _long_df(), caliber={"s": "1"}, builder_version="b1")
    panel = store.open("p", art.version)

    with pytest.raises(TypeError):
        run_min_kernel(panel, verbose=False, event_log=tmp_event_log)
    with pytest.raises(ResearchModeViolation):
        run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                       mode="formal")
    assert ResearchMode.FORMAL.value == "formal"


# --------------------------------------------------------------------------
# C2：FORMAL 拒探索态产物；EXPLORATORY 放行
# --------------------------------------------------------------------------
def test_formal_rejects_exploratory_panel_but_exploratory_runs(
        tmp_path, tmp_event_log):
    from quant_panel import ExploratoryArtifactError, Provenance, ResearchMode
    from quant_swarm.orchestration import run_min_kernel

    store = _store(tmp_path, tmp_event_log)
    art = store.write("p", _long_df(), caliber={"s": "1"},
                      builder_version="b1",
                      provenance=Provenance.EXPLORATORY)
    panel = store.open("p", art.version)

    with pytest.raises(ExploratoryArtifactError):
        run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                       mode=ResearchMode.FORMAL)

    result = run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                            mode=ResearchMode.EXPLORATORY)
    assert result["artifact_id"] == art.version


# --------------------------------------------------------------------------
# C3：无产物身份的面板在任何通道都硬拒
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
# C4 / C5：探索态运行的试验不得计入 N；绑定后不得被调用方覆盖
# --------------------------------------------------------------------------
def _panel_with(tmp_path, event_log, provenance):
    from quant_panel import Provenance
    store = _store(tmp_path, event_log)
    art = store.write("p", _long_df(), caliber={"s": "1"},
                      builder_version="b1", provenance=provenance)
    return store, store.open("p", art.version)


def test_exploratory_run_trials_never_count_in_n(tmp_path, tmp_event_log):
    from quant_panel import Provenance, ResearchMode
    from quant_swarm.orchestration import run_min_kernel

    _, panel = _panel_with(tmp_path, tmp_event_log, Provenance.EXPLORATORY)
    result = run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                            mode=ResearchMode.EXPLORATORY)
    gov = result["gov"]
    rec = gov.record_trial("b1", "h1", 0.5, 252)
    assert rec.mode == "exploratory"
    assert rec.counted_in_n is False
    assert gov.get_trial_n("b1") == 0


def test_formal_run_trials_count_in_n(tmp_path, tmp_event_log):
    from quant_panel import Provenance, ResearchMode
    from quant_swarm.orchestration import run_min_kernel

    _, panel = _panel_with(tmp_path, tmp_event_log, Provenance.PUBLISHED)
    result = run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                            mode=ResearchMode.FORMAL)
    gov = result["gov"]
    rec = gov.record_trial("b1", "h1", 0.5, 252)
    assert rec.mode == "production"
    assert rec.counted_in_n is True
    assert gov.get_trial_n("b1") == 1


def test_bound_exploratory_governance_rejects_production_mode(
        tmp_path, tmp_event_log):
    from quant_panel import (
        Provenance, ResearchMode, ResearchModeViolation,
    )
    from quant_swarm.orchestration import run_min_kernel

    _, panel = _panel_with(tmp_path, tmp_event_log, Provenance.EXPLORATORY)
    result = run_min_kernel(panel, verbose=False, event_log=tmp_event_log,
                            mode=ResearchMode.EXPLORATORY)
    gov = result["gov"]
    with pytest.raises(ResearchModeViolation):
        gov.record_trial("b1", "h2", 0.5, 252, mode="production")


# --------------------------------------------------------------------------
# C6：未知 trial mode 硬拒（防拼错导致静默不计入 N）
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
    from quant_panel import Provenance, ResearchMode, ResearchModeViolation
    from quant_swarm.core.research_mode import assert_formal
    from quant_swarm.orchestration import run_ablation, run_full

    _, panel = _panel_with(tmp_path, tmp_event_log, Provenance.PUBLISHED)

    with pytest.raises(ResearchModeViolation):
        run_ablation(panel, event_log=tmp_event_log,
                     mode=ResearchMode.EXPLORATORY)
    with pytest.raises(ResearchModeViolation):
        run_full(panel, event_log=tmp_event_log,
                 mode=ResearchMode.EXPLORATORY)

    # 负向对照：FORMAL 声明本身允许（完整跑通由 test_end_to_end 覆盖）
    assert assert_formal(ResearchMode.FORMAL, "消融") is None


# --------------------------------------------------------------------------
# C8：provenance 进版本身份（探索态不可原地转正）
# --------------------------------------------------------------------------
def test_provenance_is_part_of_version_identity(tmp_path, tmp_event_log):
    from quant_panel import ArtifactImmutable, Provenance, derive_version

    store = _store(tmp_path, tmp_event_log)
    df = _long_df()
    exp = store.write("p", df, caliber={"s": "1"}, builder_version="b1",
                      provenance=Provenance.EXPLORATORY)
    pub = store.write("p", df, caliber={"s": "1"}, builder_version="b1",
                      provenance=Provenance.PUBLISHED)
    assert exp.version != pub.version

    caliber = (("s", "1"),)
    assert derive_version("p", caliber, "h", "b1", Provenance.EXPLORATORY) != \
        derive_version("p", caliber, "h", "b1", Provenance.PUBLISHED)

    with pytest.raises(ArtifactImmutable):
        store.write("p", df, caliber={"s": "1"}, builder_version="b1",
                    provenance=Provenance.EXPLORATORY)


# --------------------------------------------------------------------------
# C9：catalog 枚举全部产物
# --------------------------------------------------------------------------
def test_catalog_enumerates_artifacts(tmp_path, tmp_event_log):
    from quant_panel import ArtifactNotFound, Provenance

    store = _store(tmp_path, tmp_event_log)
    df = _long_df()
    exp = store.write("p", df, caliber={"s": "1"}, builder_version="b1",
                      provenance=Provenance.EXPLORATORY)
    pub = store.write("p", df, caliber={"s": "2"}, builder_version="b1")

    catalog = _catalog(tmp_path, tmp_event_log)
    entries = catalog.scan()
    assert {e.version for e in entries} == {exp.version, pub.version}

    entry = catalog.get("p", exp.version)
    assert entry.provenance is Provenance.EXPLORATORY
    assert entry.n_rows == df.height
    assert entry.caliber == (("s", "1"),)
    assert entry.size_bytes > 0
    assert entry.created_at

    assert catalog.entries("p") == tuple(
        e for e in entries if e.name == "p"
    )
    assert catalog.entries("不存在的产物") == ()
    with pytest.raises(ArtifactNotFound):
        catalog.get("p", "v-nope")


# --------------------------------------------------------------------------
# C10：回收计划只针对超期探索态
# --------------------------------------------------------------------------
def _strip_created_at(store, name: str, version: str) -> None:
    """模拟历史产物：artifact.json 无 created_at。"""
    meta = store._root / name / version / "artifact.json"
    data = json.loads(meta.read_text(encoding="utf-8"))
    data.pop("created_at", None)
    meta.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_reclaim_plan_only_targets_expired_exploratory(tmp_path,
                                                       tmp_event_log):
    from quant_panel import ArtifactPinned, Provenance
    from quant_ingest.catalog import ArtifactRetentionPolicy

    store = _store(tmp_path, tmp_event_log)
    df = _long_df()
    exp = store.write("p", df, caliber={"s": "1"}, builder_version="b1",
                      provenance=Provenance.EXPLORATORY)
    pub = store.write("p", df, caliber={"s": "2"}, builder_version="b1")
    legacy = store.write("p", df, caliber={"s": "3"}, builder_version="b1",
                         provenance=Provenance.EXPLORATORY)
    _strip_created_at(store, "p", legacy.version)

    catalog = _catalog(tmp_path, tmp_event_log)
    policy = ArtifactRetentionPolicy(exploratory_days=30)

    plan = catalog.plan_reclaim(policy, now=_future(31))
    assert {c.version for c in plan.candidates} == {exp.version}

    # 未超期：空计划
    assert catalog.plan_reclaim(policy).candidates == ()

    # 已发布产物即使被 pin 也不进计划（不是候选，不报错）
    assert catalog.plan_reclaim(
        policy, pinned={("p", pub.version)}, now=_future(31)
    ).candidates == tuple(c for c in plan.candidates)

    # 探索态被 pin：硬拒
    with pytest.raises(ArtifactPinned):
        catalog.plan_reclaim(policy, pinned={("p", exp.version)},
                             now=_future(31))


# --------------------------------------------------------------------------
# C11：dry_run 默认不删；真删写事件；回收后打开硬失败
# --------------------------------------------------------------------------
def test_reclaim_dry_run_then_real_delete(tmp_path, tmp_event_log):
    from quant_panel import ArtifactNotFound, Provenance
    from quant_ingest.catalog import ArtifactRetentionPolicy
    from quant_ingest.events import ARTIFACT_RETIRED

    store = _store(tmp_path, tmp_event_log)
    exp = store.write("p", _long_df(), caliber={"s": "1"},
                      builder_version="b1",
                      provenance=Provenance.EXPLORATORY)
    catalog = _catalog(tmp_path, tmp_event_log)
    plan = catalog.plan_reclaim(ArtifactRetentionPolicy(exploratory_days=30),
                                now=_future(31))

    assert catalog.apply(plan) == ()
    assert tmp_event_log.query(ARTIFACT_RETIRED) == []
    assert store.open("p", exp.version).artifact_id == exp.version

    assert catalog.apply(plan, dry_run=False) == (f"p@{exp.version}",)
    events = tmp_event_log.query(ARTIFACT_RETIRED)
    assert len(events) == 1
    assert events[0].payload["version"] == exp.version
    assert events[0].payload["provenance"] == "exploratory"

    with pytest.raises(ArtifactNotFound):
        store.open("p", exp.version)
    assert exp.version not in store.list_versions("p")


# --------------------------------------------------------------------------
# C12：catalog 零研究侧依赖 + 事件名已登记 + 缺注入即 TypeError
# --------------------------------------------------------------------------
def test_catalog_module_has_no_research_dependency():
    from quant_ingest import events as ingest_events

    source = (PRODUCTION_DIR / "catalog.py").read_text(encoding="utf-8")
    offenders = sorted(
        m for m in _imported_modules(source)
        if m == "quant_swarm" or m.startswith("quant_swarm.")
    )
    assert offenders == [], f"catalog 依赖研究侧：{offenders}"
    assert "artifact_retired" in ingest_events.ALL_EVENTS


def test_negative_control_research_import_is_detected():
    assert _imported_modules("from quant_swarm.core.stats import X\n")
    assert _imported_modules("import polars as pl\n") == {"polars"}


def test_catalog_requires_event_log_injection(tmp_path):
    from quant_ingest.catalog import ArtifactCatalog
    from quant_ingest.layout import DataLayout

    with pytest.raises(TypeError):
        ArtifactCatalog(DataLayout(str(tmp_path)))

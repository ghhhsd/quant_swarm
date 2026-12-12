"""数据接入 ↔ 因子研究解耦的可失败断言（设计稿 §6）。

纪律：先写断言、必须先红，再写实现。断言编号与
`docs/data_research_decoupling_design.md` §6 一一对应。

本文件位于 tests/（组合根），允许同时接触生产侧与研究侧；
被断言的「研究侧」= src/quant_swarm 下除 tests 之外的全部模块，
「生产侧」= 独立包 src/quant_ingest（阶段 2 起）。
"""
import ast
import dataclasses
import inspect
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "src"
PKG = SRC / "quant_swarm"
PRODUCTION_DIR = SRC / "quant_ingest"
TESTS_DIR = PKG / "tests"
NEUTRAL_DIR = SRC / "quant_panel"

# 阶段 2 起生产侧是独立包 quant_ingest；quant_swarm.core.data 已彻底删除，
# 这里仍保留为禁用前缀，防止任何形式的死灰复燃。
PRODUCTION_PKGS = ("quant_ingest", "quant_swarm.core.data")
RESEARCH_PKGS = (
    "quant_swarm.orchestration",
    "quant_swarm.candidate_tier",
    "quant_swarm.main_tier",
    "quant_swarm.ablation",
    "quant_swarm.core.backtest",
    "quant_swarm.core.dsl",
    "quant_swarm.core.executor",
    "quant_swarm.core.features",
    "quant_swarm.core.portfolio",
    "quant_swarm.core.stats",
)


# --------------------------------------------------------------------------
# 扫描工具（静态，不 import 被测模块）
# --------------------------------------------------------------------------
def _iter_py(base: Path):
    for path in sorted(base.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        yield path


def imported_modules(source: str) -> set:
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


def research_violations(source: str) -> list:
    """研究侧源码里对生产侧包的 import（应为空）。"""
    return sorted(
        m for m in imported_modules(source)
        if any(m == p or m.startswith(p + ".") for p in PRODUCTION_PKGS)
    )


def production_violations(source: str) -> list:
    """生产侧源码里对研究侧包的 import（应为空）。"""
    return sorted(
        m for m in imported_modules(source)
        if any(m == p or m.startswith(p + ".") for p in RESEARCH_PKGS)
    )


def neutral_violations(source: str) -> list:
    """中立包源码里对 quant_swarm 的 import（应为空）。"""
    return sorted(
        m for m in imported_modules(source)
        if m == "quant_swarm" or m.startswith("quant_swarm.")
    )


def _research_files():
    for path in _iter_py(PKG):
        rel = path.relative_to(PKG)
        if rel.parts[0] == "tests":
            continue
        yield path


# --------------------------------------------------------------------------
# A1：研究侧不得 import 生产侧
# --------------------------------------------------------------------------
def test_research_modules_never_import_production():
    offenders = []
    for path in _research_files():
        bad = research_violations(path.read_text(encoding="utf-8"))
        if bad:
            offenders.append(f"{path.relative_to(ROOT)}: {bad}")
    assert offenders == [], "研究侧模块依赖生产侧：\n" + "\n".join(offenders)


def test_negative_control_research_import_is_detected():
    source = "from quant_ingest import DataLayout\n"
    assert research_violations(source) == ["quant_ingest"]
    source2 = "import quant_ingest.artifact_store as s\n"
    assert research_violations(source2) == ["quant_ingest.artifact_store"]
    source3 = "from quant_swarm.core.data import DataLayout\n"
    assert research_violations(source3) == ["quant_swarm.core.data"]
    assert research_violations("from quant_panel import Panel\n") == []


# --------------------------------------------------------------------------
# A2：中立包对 quant_swarm 零依赖
# --------------------------------------------------------------------------
def test_neutral_package_has_no_quant_swarm_dependency():
    assert NEUTRAL_DIR.is_dir(), "中立包 quant_panel 不存在"
    offenders = []
    for path in _iter_py(NEUTRAL_DIR):
        bad = neutral_violations(path.read_text(encoding="utf-8"))
        if bad:
            offenders.append(f"{path.relative_to(ROOT)}: {bad}")
    assert offenders == [], "中立包依赖 quant_swarm：\n" + "\n".join(offenders)


def test_negative_control_neutral_dependency_is_detected():
    assert neutral_violations("from quant_swarm.core.data import DataLayout\n")
    assert neutral_violations("import quant_swarm\n")
    assert neutral_violations("import polars as pl\n") == []


# --------------------------------------------------------------------------
# A3：生产侧不得 import 研究侧
# --------------------------------------------------------------------------
def test_production_modules_never_import_research():
    assert PRODUCTION_DIR.is_dir(), (
        f"生产侧目录 {PRODUCTION_DIR} 不存在：扫描空目录会让本断言假绿"
    )
    offenders = []
    for path in _iter_py(PRODUCTION_DIR):
        bad = production_violations(path.read_text(encoding="utf-8"))
        if bad:
            offenders.append(f"{path.relative_to(ROOT)}: {bad}")
    assert offenders == [], "生产侧模块依赖研究侧：\n" + "\n".join(offenders)


def test_negative_control_production_import_is_detected():
    assert production_violations("from quant_swarm.core.backtest import PanelData\n")
    assert production_violations("import quant_swarm.orchestration.run_full\n")
    assert production_violations("from quant_panel import Panel\n") == []


# --------------------------------------------------------------------------
# 组合根工具：产出一个可打开的产物
# --------------------------------------------------------------------------
def _long_df(n_days: int = 120, n_assets: int = 10):
    from quant_ingest import (
        SyntheticDataGenerator, SyntheticDataConfig,
    )
    cfg = SyntheticDataConfig(n_days=n_days, n_assets=n_assets, seed=7)
    return SyntheticDataGenerator(cfg).generate()


def _store(tmp_path, tmp_event_log):
    from quant_ingest.artifact_store import ParquetArtifactStore
    from quant_ingest.layout import DataLayout
    return ParquetArtifactStore(DataLayout(str(tmp_path)),
                                event_log=tmp_event_log)


# --------------------------------------------------------------------------
# A4：产物 write-once
# --------------------------------------------------------------------------
def test_artifact_is_write_once(tmp_path, tmp_event_log):
    from quant_panel import ArtifactImmutable

    store = _store(tmp_path, tmp_event_log)
    df = _long_df()
    store.write("panel_x", df, caliber={"source_id": "synthetic"},
                builder_version="b1")
    with pytest.raises(ArtifactImmutable):
        store.write("panel_x", df, caliber={"source_id": "synthetic"},
                    builder_version="b1")


# --------------------------------------------------------------------------
# A5：必须钉版本（无 latest、无默认版本）
# --------------------------------------------------------------------------
def test_reader_open_requires_pinned_version(tmp_path, tmp_event_log):
    from quant_panel import PanelReader, VersionNotPinned

    assert (inspect.signature(PanelReader.open)
            .parameters["version"].default is inspect.Parameter.empty)

    store = _store(tmp_path, tmp_event_log)
    art = store.write("panel_x", _long_df(), caliber={"source_id": "s"},
                      builder_version="b1")
    with pytest.raises(TypeError):
        store.open("panel_x")  # 少传版本：没有 latest 可用
    with pytest.raises(VersionNotPinned):
        store.open("panel_x", "")
    assert store.open("panel_x", art.version).artifact_id == art.version


def test_open_unknown_version_is_hard_failure(tmp_path, tmp_event_log):
    from quant_panel import ArtifactNotFound

    store = _store(tmp_path, tmp_event_log)
    store.write("panel_x", _long_df(), caliber={"source_id": "s"},
                builder_version="b1")
    with pytest.raises(ArtifactNotFound):
        store.open("panel_x", "v-does-not-exist")


# --------------------------------------------------------------------------
# A6：研究入口只接受 Panel
# --------------------------------------------------------------------------
FORBIDDEN_ENTRY_PARAMS = {
    "data_source", "layout", "base_source_id", "n_days", "n_assets",
}


def test_research_entries_accept_only_panel():
    from quant_swarm.orchestration import (
        run_min_kernel, run_shadow, run_ablation, run_full,
    )
    for fn in (run_min_kernel, run_shadow, run_ablation, run_full):
        params = set(inspect.signature(fn).parameters)
        assert not (params & FORBIDDEN_ENTRY_PARAMS), (
            f"{fn.__name__} 仍带数据来源参数：{params & FORBIDDEN_ENTRY_PARAMS}"
        )
        assert "panel" in params, f"{fn.__name__} 缺少 panel 参数"


# --------------------------------------------------------------------------
# A7：研究侧对象不暴露路径 / 源身份 / join 能力
# --------------------------------------------------------------------------
def test_panel_and_reader_expose_no_production_details():
    from quant_panel import Panel, PanelReader

    field_names = {f.name for f in dataclasses.fields(Panel)}
    assert not (field_names & {"path", "source_id", "layout", "root"}), (
        f"Panel 暴露生产侧细节：{field_names}"
    )
    for forbidden in ("join", "read_parquet", "open", "write"):
        assert not hasattr(Panel, forbidden), f"Panel 不应具备 {forbidden}"

    assert set(PanelReader.__abstractmethods__) == {"open", "list_versions"}


# --------------------------------------------------------------------------
# A8：探索态 / 无产物身份的面板不得计入 N
# --------------------------------------------------------------------------
def test_exploratory_or_anonymous_panel_is_not_countable():
    from quant_panel import (
        ExploratoryArtifactError, Panel, Provenance, assert_countable,
    )

    exploratory = Panel(fields={}, dates=[], assets=[], contract_hash="c",
                        artifact_id="a1",
                        provenance=Provenance.EXPLORATORY)
    with pytest.raises(ExploratoryArtifactError):
        assert_countable(exploratory)

    anonymous = Panel(fields={}, dates=[], assets=[], contract_hash="c",
                      artifact_id="")
    with pytest.raises(ExploratoryArtifactError):
        assert_countable(anonymous)

    published = Panel(fields={}, dates=[], assets=[], contract_hash="c",
                      artifact_id="a2", provenance=Provenance.PUBLISHED)
    assert_countable(published) is None


def test_research_entry_rejects_exploratory_panel(tmp_path, tmp_event_log):
    from quant_panel import (
        ExploratoryArtifactError, Provenance, ResearchMode,
    )
    from quant_swarm.orchestration import run_min_kernel

    store = _store(tmp_path, tmp_event_log)
    art = store.write("panel_x", _long_df(), caliber={"source_id": "s"},
                      builder_version="b1", provenance=Provenance.EXPLORATORY)
    panel = store.open("panel_x", art.version)
    with pytest.raises(ExploratoryArtifactError):
        run_min_kernel(panel, verbose=False, mode=ResearchMode.FORMAL,
                       event_log=tmp_event_log)


# --------------------------------------------------------------------------
# A9：口径变更必然产生新版本（版本不可手写）
# --------------------------------------------------------------------------
def test_caliber_change_forces_new_version(tmp_path, tmp_event_log):
    store = _store(tmp_path, tmp_event_log)
    df = _long_df()
    qfq = store.write("panel_x", df, caliber={"adjust_mode": "qfq"},
                      builder_version="b1")
    hfq = store.write("panel_x", df, caliber={"adjust_mode": "hfq"},
                      builder_version="b1")
    assert qfq.version != hfq.version
    assert set(store.list_versions("panel_x")) == {qfq.version, hfq.version}
    assert "version" not in inspect.signature(store.write).parameters


# --------------------------------------------------------------------------
# 端到端：组合根产出产物 → 研究侧只吃 Panel
# --------------------------------------------------------------------------
def test_research_entry_runs_on_artifact_panel(tmp_path, tmp_event_log):
    from quant_panel import ResearchMode
    from quant_swarm.orchestration import run_min_kernel

    store = _store(tmp_path, tmp_event_log)
    art = store.write("panel_x", _long_df(), caliber={"source_id": "s"},
                      builder_version="b1")
    panel = store.open("panel_x", art.version)

    result = run_min_kernel(panel, verbose=False, mode=ResearchMode.FORMAL,
                            event_log=tmp_event_log)
    assert result["panel"] is panel
    assert result["kernel_result"].n_tested >= 0
    assert panel.artifact_id == art.version

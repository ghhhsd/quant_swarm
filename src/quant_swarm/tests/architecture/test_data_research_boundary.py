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
    # 负向对照用 A′ 主链路现存模块，避免引用已删的 artifact_store
    source2 = "import quant_ingest.fused_panel as s\n"
    assert research_violations(source2) == ["quant_ingest.fused_panel"]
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
    assert production_violations("import quant_swarm.orchestration.orchestrator\n")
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


def _fused_panel(tmp_path, tmp_event_log, *, mode=None):
    """A′ 组合根工具：合成数据 ingest 到 fused → 薄适配读 Panel。"""
    from quant_ingest import (
        DataLayout, IngestPipeline, load_fused_panel,
    )
    from quant_panel import ResearchMode as RM
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(
        _long_df(), source_id="fused")
    return load_fused_panel(
        str(tmp_path), start_date="2018-01-01", end_date="2018-06-30",
        mode=mode or RM.FORMAL,
    )


# --------------------------------------------------------------------------
# A4（A′）：fused 指纹稳定、不可手写（替代产物 write-once）
# --------------------------------------------------------------------------
def test_fused_fingerprint_is_stable_and_not_handwritten(tmp_path, tmp_event_log):
    from quant_ingest import (
        DataLayout, compute_fused_fingerprint, load_fused_panel,
    )

    panel = _fused_panel(tmp_path, tmp_event_log)
    # 同一份 fused 重算指纹一致；身份来自数据、不接受手写 version 参数
    fused_dir = DataLayout(str(tmp_path)).source_parquet_dir("fused")
    assert panel.artifact_id == compute_fused_fingerprint(
        fused_dir, "2018-01-01", "2018-06-30",
    )
    assert "version" not in inspect.signature(load_fused_panel).parameters


# --------------------------------------------------------------------------
# A5（A′）：窗口必填（替代"必须钉版本"）——无窗口会随每日新增误报
# --------------------------------------------------------------------------
def test_load_fused_panel_requires_window(tmp_path, tmp_event_log):
    from quant_ingest import load_fused_panel
    from quant_panel import ResearchMode

    _fused_panel(tmp_path, tmp_event_log)
    with pytest.raises(ValueError, match="窗口必填"):
        load_fused_panel(str(tmp_path), start_date="", end_date="2018-06-30",
                         mode=ResearchMode.FORMAL)
    # 缺 fused 数据目录是硬失败（不静默回退合成）
    from quant_ingest import DataLayout
    empty = DataLayout(str(tmp_path / "empty")).ensure_dirs()
    with pytest.raises(Exception):
        load_fused_panel(str(empty.root), start_date="2018-01-01",
                         end_date="2018-06-30", mode=ResearchMode.FORMAL)


# --------------------------------------------------------------------------
# A6：研究入口只接受 Panel
# --------------------------------------------------------------------------
FORBIDDEN_ENTRY_PARAMS = {
    "data_source", "layout", "base_source_id", "n_days", "n_assets",
}


def test_research_entries_accept_only_panel():
    """链 B（Orchestrator）只吃 Panel 值对象，不带数据源参数（Q68 迁移）。"""
    from quant_swarm.orchestration.orchestrator import Orchestrator

    params = set(inspect.signature(Orchestrator.__init__).parameters)
    assert not (params & FORBIDDEN_ENTRY_PARAMS), (
        f"Orchestrator 仍带数据来源参数：{params & FORBIDDEN_ENTRY_PARAMS}"
    )
    assert "panel" in params
    # 生产入口同样只从组合根拿 panel（静态断言，防数据源参数回潮）
    # Q91 组合根真相源已收编到 qops；脚本入口只是 shim，断言必须打真相源。
    src = (ROOT / "src" / "qops" / "composition_root.py").read_text(encoding="utf-8")
    assert "_build_panel(args)" in src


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
    """FORMAL 入口拒探索态产物——门控组件级（Q68 链 A 删除后迁移）。"""
    from quant_panel import ExploratoryArtifactError, ResearchMode, assert_mode_consistent

    # A′：provenance 由运行参数 mode 派生（Q39②），探索态面板打探索标记
    panel = _fused_panel(tmp_path, tmp_event_log, mode=ResearchMode.EXPLORATORY)
    with pytest.raises(ExploratoryArtifactError):
        assert_mode_consistent(ResearchMode.FORMAL, panel)


# --------------------------------------------------------------------------
# A9（A′）：历史改写必然改变指纹（原"口径变版本"的数据侧不变量）
# --------------------------------------------------------------------------
def test_history_rewrite_changes_fingerprint(tmp_path, tmp_event_log):
    import hashlib
    import json
    from quant_ingest import DataLayout, compute_fused_fingerprint

    DataLayout(str(tmp_path)).ensure_dirs()
    _fused_panel(tmp_path, tmp_event_log)
    fused = DataLayout(str(tmp_path)).source_parquet_dir("fused")
    before = compute_fused_fingerprint(fused, "2018-01-01", "2018-06-30")
    part = sorted(fused.glob("date=*"))[0]
    marker = part / "_SUCCESS"
    d = json.loads(marker.read_text(encoding="utf-8"))
    for f in d["files"]:
        if f.get("partition") == part.name:
            f["checksum"] = hashlib.sha256(b"changed").hexdigest()
    marker.write_text(json.dumps(d, sort_keys=True), encoding="utf-8")
    after = compute_fused_fingerprint(fused, "2018-01-01", "2018-06-30")
    assert after != before  # 历史改写 → 指纹变 → 重放会 DataChangedError


# --------------------------------------------------------------------------
# 端到端：组合根从 fused 读 Panel → 研究侧只吃 Panel
# --------------------------------------------------------------------------
def test_research_entry_runs_on_fused_panel(tmp_path, tmp_event_log):
    """fused Panel 可直接喂给链 B Orchestrator（PanelData=Panel 同构）。

    Q68：链 A 内核删除后，"研究侧只吃 fused Panel"由 Panel 契约 +
    Orchestrator 注入验证；真跑 12 步见 test_agent_cycle_entry.py。
    """
    from quant_panel import ResearchMode, assert_mode_consistent
    from quant_swarm.core.backtest import PanelData
    from quant_swarm.orchestration.orchestrator import Orchestrator

    panel = _fused_panel(tmp_path, tmp_event_log)
    assert_mode_consistent(ResearchMode.FORMAL, panel)
    # PanelData 就是 Panel（同一值对象），Orchestrator 可直接吃
    assert PanelData is type(panel)
    orch = Orchestrator(event_log=tmp_event_log, panel=panel)
    assert orch.panel is panel
    assert len(panel.artifact_id) == 64  # fused 指纹身份


# --------------------------------------------------------------------------
# Q12（2026-12-13）：JSONL EventLog 只做旧备份兼容，不进生产装配
# --------------------------------------------------------------------------
def _jsonl_event_log_imports(source: str) -> list:
    """静态扫描源码里的 JSONL EventLog 导入（不 import 被测模块）。"""
    hits = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "EventLog":
                    hits.append((node.module or "", alias.name))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "EventLog" or alias.name.endswith(".EventLog"):
                    hits.append((alias.name, alias.name))
    return hits


def test_jsonl_event_log_is_compatibility_only(tmp_path):
    """生产装配只用 SqliteEventLog；JSONL 读取器限于旧备份兼容路径。"""
    # 四个白名单：JSONL 实现自身、包入口导出、旧备份恢复、旧格式观测。
    allowed = {
        PKG / "core" / "event_log" / "event_log.py",
        PKG / "core" / "event_log" / "__init__.py",
        PKG / "core" / "storage" / "backup.py",
        PKG / "core" / "storage" / "observability.py",
    }
    violations = []
    for path in _iter_py(PKG):
        if TESTS_DIR in path.parents or path in allowed:
            continue
        if _jsonl_event_log_imports(path.read_text(encoding="utf-8")):
            violations.append(str(path.relative_to(ROOT)))
    assert violations == []  # 业务模块一律不得使用 JSONL 事实源

    # 负向对照：扫描器确实能识别违规源码（防止守卫变成恒真断言）
    bad = "from quant_swarm.core.event_log import EventLog\n"
    assert _jsonl_event_log_imports(bad) == [
        ("quant_swarm.core.event_log", "EventLog")
    ]

    # 运行时：组合根工厂只生产 SQLite 事实源
    from quant_swarm.core.event_log import SqliteEventLog, create_event_log
    assert isinstance(create_event_log(str(tmp_path / "events.db")),
                      SqliteEventLog)

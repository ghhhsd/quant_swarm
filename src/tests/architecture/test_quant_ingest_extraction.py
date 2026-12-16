"""阶段 2 可失败断言：生产侧物理迁出为 `qdata`（设计稿 §10.7）。

纪律：先写断言、必须先红，再写实现。编号与设计稿 §10.7 的 B1–B8 一一对应
（B5 的字面量扫描落在事件名守护测试 `tests/core/test_event_name_registry.py`，
本文件只断言真相源归属与不重复登记）。

本文件位于 tests/（组合根）：唯一允许同时接触 `qdata` 与 `quant_swarm`
的位置。
"""
from __future__ import annotations

import ast
import importlib
import inspect
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src"
PKG = SRC / "quant_swarm"
INGEST_DIR = SRC / "qdata"
INGEST_PKG = "qdata"

# 从 core/data 迁出的模块（A′ 删除 artifact_store / panel_artifact 产物层）
# 不含已删除的 contract.py shim 与 compat.py 死代码。
MOVED_MODULES = {
    "adjust", "aligner", "baostock_source", "cninfo_source",
    "dtype_contract", "eastmoney_flow_source", "ftshare_source",
    "fundamental_source", "index_manager", "ingest", "layout", "manifest",
    "panel_builder", "parquet_source", "registry", "source",
    "st_intervals", "synthetic", "tencent_source", "universe_source", "version",
    "wudao_source", "zhitu_source",
}
# 从 core/storage 迁出的两个存储原语 + 阶段 2 / A′ 新增模块
EXTRA_MODULES = {
    "atomic_replace", "events", "event_sink", "fused_panel",
}

# 生产侧对外构造中必须显式注入事件日志的入口（缺注入即 TypeError）
# A′：ParquetArtifactStore 随产物层删除，移出本清单。
SINK_REQUIRED_FACTORIES = (
    ("qdata", "IngestPipeline"),
    ("qdata", "MultiSourceAligner"),
    ("qdata", "MultiIndexManager"),
    ("qdata", "ParquetDataSource"),
    ("qdata", "DataSourceRegistry"),
    ("qdata.manifest", "ManifestBuilder"),
    ("qdata.manifest", "BatchCommitLog"),
    ("qdata.atomic_replace", "AtomicFileCommitter"),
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


def quant_swarm_imports(source: str) -> list:
    return sorted(m for m in imported_modules(source)
                  if m == "quant_swarm" or m.startswith("quant_swarm."))


def ingest_imports(source: str) -> list:
    return sorted(m for m in imported_modules(source)
                  if m == INGEST_PKG or m.startswith(INGEST_PKG + "."))


def _research_files():
    """Q98：研究侧生产代码真相源在 q* 包（旧 quant_swarm shim 已删）。

    扫描除 qdata 外的全部 q* 包，断言研究侧不依赖生产侧 ingest。
    """
    # qops 是组合根（合法装配点，必须 import qdata 完成 ingest→研究侧接线），
    # 不属于"研究侧不得依赖数据侧"的约束对象，故排除。
    truth_packages = (
        "qledger", "qpanel", "qstats", "qkernel", "qagents",
        "qverdict", "qorchestrator", "qllm", "qcommon", "qharness",
    )
    for pkg in truth_packages:
        base = SRC / pkg
        if not base.is_dir():
            continue
        for path in _iter_py(base):
            if "tests" in path.parts:
                continue
            yield path


def _module_level_sink_names(source: str) -> list:
    """模块级（全局）事件日志/sink 赋值名：出现即等于允许静默兜底。"""
    tree = ast.parse(source)
    names = []
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = [t for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target]
        for target in targets:
            if re.search(r"event_log|sink", target.id, re.IGNORECASE):
                names.append(target.id)
    return names


def _event_log_has_default(fn) -> bool:
    param = inspect.signature(fn).parameters.get("event_log")
    assert param is not None, f"{fn.__qualname__} 缺 event_log 参数"
    return param.default is not inspect.Parameter.empty


# --------------------------------------------------------------------------
# B1：qdata 对 quant_swarm 零依赖
# --------------------------------------------------------------------------
def test_ingest_has_no_quant_swarm_import():
    assert INGEST_DIR.is_dir(), "生产侧包 src/qdata 不存在（阶段 2 未实施）"
    offenders = []
    for path in _iter_py(INGEST_DIR):
        bad = quant_swarm_imports(path.read_text(encoding="utf-8"))
        if bad:
            offenders.append(f"{path.relative_to(ROOT)}: {bad}")
    assert offenders == [], (
        "生产侧反向依赖 quant_swarm，独立发包失效：\n" + "\n".join(offenders)
    )


def test_negative_control_ingest_quant_swarm_import_is_detected():
    assert quant_swarm_imports(
        "from quant_swarm.core.event_log import SqliteEventLog\n"
    ) == ["quant_swarm.core.event_log"]
    assert quant_swarm_imports("import quant_swarm.core.events\n") == [
        "quant_swarm.core.events"
    ]
    assert quant_swarm_imports("from qpanel import Panel\n") == []
    assert quant_swarm_imports("from qdata.layout import DataLayout\n") == []


# --------------------------------------------------------------------------
# B2：屏蔽 quant_swarm 后 qdata 仍可跑关键路径
# --------------------------------------------------------------------------
_BLOCKER_SNIPPET = r"""
import sys
import tempfile
from pathlib import Path


class _BlockQuantSwarm:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "quant_swarm" or fullname.startswith("quant_swarm."):
            raise ImportError("BLOCKED: " + fullname)
        return None


sys.meta_path.insert(0, _BlockQuantSwarm())

# 负向对照：blocker 必须真的挡住 quant_swarm（否则下面是假阳性）
try:
    import quant_swarm  # noqa: F401
except ImportError as e:
    assert "BLOCKED" in str(e), f"blocker 未生效: {e}"
else:
    raise AssertionError("blocker 失效：quant_swarm 仍可导入")

from qdata import (
    DataLayout, IngestPipeline, SyntheticDataConfig, SyntheticDataGenerator,
    load_fused_panel,
)
from qpanel import ResearchMode


class _StubSink:
    '''生产侧对事件日志的全部需求：append + query。'''

    def __init__(self):
        self.events = []

    def append(self, event_type, payload, **kwargs):
        self.events.append((event_type, payload))

        class _Ev:
            content_hash = 'stub-' + str(len(self.events))
        return _Ev()

    def query(self, event_type, **kwargs):
        return []


tmp = Path(tempfile.mkdtemp())
layout = DataLayout(str(tmp)).ensure_dirs()
df = SyntheticDataGenerator(
    SyntheticDataConfig(n_days=120, n_assets=10, seed=7)
).generate()
IngestPipeline(layout, event_log=_StubSink()).ingest_dataframe(
    df, source_id="fused")
panel = load_fused_panel(
    str(tmp), start_date="2018-01-01", end_date="2018-06-30",
    mode=ResearchMode.FORMAL)
assert len(panel.artifact_id) == 64
assert panel.shape() == (120, 10)
print("ISOLATED_OK")
"""


def test_ingest_runs_without_quant_swarm():
    """真正的独立发包判据：屏蔽主项目后仍能产出并钉版本打开产物。"""
    proc = subprocess.run(
        [sys.executable, "-c", _BLOCKER_SNIPPET],
        capture_output=True, text=True, timeout=180,
    )
    assert proc.returncode == 0, (
        f"隔离环境失败 (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "ISOLATED_OK" in proc.stdout


# --------------------------------------------------------------------------
# B3：quant_swarm.core.data 彻底删除（不留 shim）
# --------------------------------------------------------------------------
def test_quant_swarm_core_data_is_deleted():
    assert not (PKG / "core" / "data").exists(), (
        "quant_swarm.core.data 目录仍在：阶段 2 要求彻底删除，不留 shim / 转发层"
    )
    for name in [n for n in sys.modules
                 if n == "quant_swarm.core.data"
                 or n.startswith("quant_swarm.core.data.")]:
        del sys.modules[name]
    with pytest.raises(ImportError):
        importlib.import_module("quant_swarm.core.data")


# --------------------------------------------------------------------------
# B4：研究侧不得 import qdata
# --------------------------------------------------------------------------
def test_research_modules_never_import_ingest():
    scanned = 0
    offenders = []
    for path in _research_files():
        scanned += 1
        bad = ingest_imports(path.read_text(encoding="utf-8"))
        if bad:
            offenders.append(f"{path.relative_to(ROOT)}: {bad}")
    assert scanned > 50, f"研究侧扫描文件数异常（{scanned}），断言可能假绿"
    assert offenders == [], "研究侧模块依赖生产侧：\n" + "\n".join(offenders)


def test_negative_control_research_ingest_import_is_detected():
    assert ingest_imports("from qdata import DataLayout\n") == ["qdata"]
    # 负向对照用 A′ 主链路现存模块，避免引用已删的 artifact_store
    assert ingest_imports("import qdata.fused_panel as s\n") == [
        "qdata.fused_panel"
    ]
    assert ingest_imports("from qpanel import Panel\n") == []


# --------------------------------------------------------------------------
# B5：事件名真相源归属（字面量扫描见 test_event_name_registry.py）
# --------------------------------------------------------------------------
def test_data_event_names_live_in_ingest_only():
    from qdata import events as ingest_events
    from qledger import events as swarm_events

    for name in ("DATA_BATCH_COMMITTED", "INGEST_COMPLETED", "ARTIFACT_WRITTEN",
                 "ARTIFACT_OPENED", "MULTI_SOURCE_ALIGNED",
                 "TWO_PHASE_COMMIT_COMPLETED"):
        assert hasattr(ingest_events, name), f"qdata.events 缺 {name}"
        assert not hasattr(swarm_events, name), (
            f"{name} 仍在研究侧 qledger.events：真相源必须唯一，不得双登记"
        )

    overlap = set(ingest_events.ALL_EVENTS) & set(swarm_events.ALL_EVENTS)
    assert not overlap, f"事件名在两个包重复登记：{sorted(overlap)}"


# --------------------------------------------------------------------------
# B6：独立打包清单完整
# --------------------------------------------------------------------------
def test_ingest_standalone_packaging_manifest():
    pyproject = INGEST_DIR / "pyproject.toml"
    readme = INGEST_DIR / "README.md"
    assert pyproject.exists(), "qdata 缺独立 pyproject.toml，无法单独发包"
    assert readme.exists(), "qdata 缺 README.md"

    text = pyproject.read_text(encoding="utf-8")
    assert 'name = "qdata"' in text
    assert "quant-swarm" not in text.lower(), "独立包不得依赖 quant-swarm"
    for dep in ("qpanel", "polars", "numpy"):
        assert dep in text, f"独立包依赖清单缺 {dep}"
    # Q46：manifest_v2 已删除，scipy 只服务其 RuntimeFingerprint，依赖须清除
    assert "scipy" not in text, "独立包仍声明已删模块的专属依赖 scipy"

    names = {p.stem for p in INGEST_DIR.glob("*.py")}
    missing = (MOVED_MODULES | EXTRA_MODULES | {"__init__"}) - names
    assert not missing, f"qdata 缺模块: {sorted(missing)}"


# --------------------------------------------------------------------------
# B7：事件日志必须显式注入（无默认、无全局 sink）
# --------------------------------------------------------------------------
def test_event_sink_injection_has_no_default():
    for module_name, attr in SINK_REQUIRED_FACTORIES:
        factory = getattr(importlib.import_module(module_name), attr)
        assert not _event_log_has_default(factory), (
            f"{module_name}.{attr} 的 event_log 带默认值：缺注入会静默兜底"
        )


def test_missing_sink_injection_is_type_error(tmp_path):
    from qdata import DataLayout, IngestPipeline

    layout = DataLayout(str(tmp_path))
    with pytest.raises(TypeError):
        IngestPipeline(layout)


def test_ingest_has_no_module_level_sink():
    offenders = []
    for path in _iter_py(INGEST_DIR):
        bad = _module_level_sink_names(path.read_text(encoding="utf-8"))
        if bad:
            offenders.append(f"{path.relative_to(ROOT)}: {bad}")
    assert offenders == [], (
        "qdata 出现模块级事件日志/sink 全局量（等于允许静默兜底）：\n"
        + "\n".join(offenders)
    )


def test_negative_control_default_sink_is_detected():
    def with_default(layout, *, event_log=None):
        return layout

    def without_default(layout, *, event_log):
        return layout

    assert _event_log_has_default(with_default) is True
    assert _event_log_has_default(without_default) is False
    assert _module_level_sink_names("_EVENT_LOG = None\n") == ["_EVENT_LOG"]
    assert _module_level_sink_names("x = 1\n") == []


# --------------------------------------------------------------------------
# B8：组合根端到端（注入 SqliteEventLog）
# --------------------------------------------------------------------------
def test_composition_root_end_to_end(tmp_path, tmp_event_log):
    """B8：ingest→fused→研究侧 Panel 组合根通（Q68 迁到链 B 入口）。

    真跑 12 步见 test_agent_cycle_entry.py；此处只验证数据侧边界：
    fused Panel 带指纹身份喂给链 B 的 Orchestrator 注入点。
    """
    from qpanel import ResearchMode
    from qdata import (
        DataLayout, IngestPipeline, generate_synthetic_data, load_fused_panel,
    )
    from qorchestrator.orchestrator import Orchestrator

    layout = DataLayout(str(tmp_path)).ensure_dirs()
    IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(
        generate_synthetic_data(120, 10, seed=7), source_id="fused",
    )
    panel = load_fused_panel(
        str(tmp_path), start_date="2018-01-01", end_date="2018-06-30",
        mode=ResearchMode.FORMAL,
    )

    orch = Orchestrator(event_log=tmp_event_log, panel=panel)
    assert orch.panel is panel
    assert panel.artifact_id
    assert panel.shape() == (120, 10)

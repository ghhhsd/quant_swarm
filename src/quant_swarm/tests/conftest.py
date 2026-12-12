"""
pytest 共享 fixture。

提供：
- tmp_event_log：临时事件日志
- synthetic_data：合成数据 DataFrame
- synthetic_panel：面板数据
- gov：L0 治理层
- committed_gate：已 commit 的 VaG 门控
"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

# 确保 src（quant_swarm 包的父目录）在 sys.path 中（如果未 pip install -e .）。
# conftest 位于 src/quant_swarm/tests/，故向上三级到 src/。
_SRC = Path(__file__).resolve().parent.parent.parent
if _SRC.exists() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


@pytest.fixture
def tmp_event_log(tmp_path):
    """临时事件日志。"""
    from quant_swarm.core.event_log import SqliteEventLog
    return SqliteEventLog(str(tmp_path / "events.db"))


@pytest.fixture
def synthetic_data():
    """合成数据 DataFrame。"""
    from quant_swarm.core.data import (
        SyntheticDataGenerator, SyntheticDataConfig,
    )
    config = SyntheticDataConfig(n_days=300, n_assets=20, seed=42)
    return SyntheticDataGenerator(config).generate()


@pytest.fixture
def synthetic_panel(synthetic_data):
    """面板数据。"""
    from quant_swarm.core.data import PanelBuilder
    return PanelBuilder().build(synthetic_data)


@pytest.fixture
def artifact_panel(tmp_path, tmp_event_log):
    """组合根：生产侧物化产物 → 研究侧钉版本打开。"""
    from quant_swarm.core.data import (
        DataLayout, ParquetArtifactStore,
        SyntheticDataGenerator, SyntheticDataConfig,
    )
    df = SyntheticDataGenerator(
        SyntheticDataConfig(n_days=400, n_assets=20, seed=42)
    ).generate()
    store = ParquetArtifactStore(DataLayout(str(tmp_path)),
                                 event_log=tmp_event_log)
    artifact = store.write("panel_test", df,
                           caliber={"source_id": "synthetic"},
                           builder_version="test-1")
    return store.open("panel_test", artifact.version)


@pytest.fixture
def gov(tmp_event_log):
    """L0 治理层（已启动一轮）。"""
    from quant_swarm.main_tier.l0_governance import GovernanceLayer
    from quant_swarm.core.config import GLOBAL_KERNEL, GLOBAL_THRESHOLDS
    g = GovernanceLayer(GLOBAL_KERNEL, GLOBAL_THRESHOLDS,
                        event_log=tmp_event_log)
    g.start_round(budget_n=20, triggered_by="test")
    return g


@pytest.fixture
def committed_gate(gov):
    """已 commit 的 VaG 门控（组合 Sharpe 用桩函数）。"""
    from quant_swarm.main_tier.l5_vag import VaGGate
    return VaGGate(gov, portfolio_sharpe_fn=lambda codes: 0.5,
                   event_log=gov.event_log)
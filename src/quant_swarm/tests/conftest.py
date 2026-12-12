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
    from quant_ingest import (
        SyntheticDataGenerator, SyntheticDataConfig,
    )
    config = SyntheticDataConfig(n_days=300, n_assets=20, seed=42)
    return SyntheticDataGenerator(config).generate()


@pytest.fixture
def synthetic_panel(synthetic_data):
    """面板数据。"""
    from quant_ingest import PanelBuilder
    return PanelBuilder().build(synthetic_data)


@pytest.fixture
def fused_panel(tmp_path, tmp_event_log):
    """A′ 组合根：合成数据 ingest 到 fused 分区 → 薄适配读 Panel。

    替代旧 artifact_panel（产物层已删）。窗口覆盖合成数据全程，research
    入口只吃这个 Panel；数据身份 = 窗口内 fused 指纹（Q32/Q36）。
    """
    from quant_ingest import (
        DataLayout, IngestPipeline, SyntheticDataConfig,
        SyntheticDataGenerator, load_fused_panel,
    )
    from quant_panel import ResearchMode

    layout = DataLayout(str(tmp_path)).ensure_dirs()
    cfg = SyntheticDataConfig(n_days=400, n_assets=20, seed=42)
    df = SyntheticDataGenerator(cfg).generate()
    IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(
        df, source_id="fused",
    )
    # 合成数据默认从 cfg.start_date=2018-01-01 起，取全程窗口
    dates = df["date"]
    start, end = str(dates.min()), str(dates.max())
    return load_fused_panel(str(tmp_path), start_date=start, end_date=end,
                            mode=ResearchMode.FORMAL)


@pytest.fixture
def artifact_panel(fused_panel):
    """向后兼容别名：旧测试用 artifact_panel，实际返回 fused Panel。"""
    return fused_panel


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
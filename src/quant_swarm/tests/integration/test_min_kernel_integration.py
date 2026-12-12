"""
最小内核集成测试（端到端）。

验证"数据 → 回测 → 门控 → 组合 PnL"完整链路。
"""
import pytest

from quant_swarm.core.data import SyntheticDataGenerator, SyntheticDataConfig
from quant_swarm.core.backtest import PanelBuilder
from quant_swarm.core.portfolio import PortfolioConfig, PortfolioBuilder
from quant_swarm.core.config import GLOBAL_KERNEL, GLOBAL_THRESHOLDS
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.main_tier.l5_vag import VaGGate


def test_min_kernel_pipeline(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))

    # 1) 数据
    config = SyntheticDataConfig(n_days=600, n_assets=30, seed=42)
    df = SyntheticDataGenerator(config).generate()
    panel = PanelBuilder().build(df)

    # 2) L0
    gov = GovernanceLayer(GLOBAL_KERNEL, GLOBAL_THRESHOLDS, event_log=log)
    gov.start_round(budget_n=10, triggered_by="integration_test")

    # 3) 组合 PnL 函数
    def portfolio_sharpe_fn(codes):
        if not codes:
            return 0.0
        config = PortfolioConfig(weighting="equal", cost_scenario="base")
        builder = PortfolioBuilder(panel, config)
        return builder.build(codes).net_sharpe

    # 4) 门控
    gate = VaGGate(gov, portfolio_sharpe_fn, event_log=log)

    # 5) 最小内核
    from quant_swarm.ablation.minimal_kernel import MinimalKernel
    kernel = MinimalKernel(panel, GLOBAL_KERNEL, event_log=log)
    kernel.attach_gate(gate)
    result = kernel.run(round_idx=1)

    # 验证
    assert result.n_tested > 0
    assert result.portfolio is not None
    assert result.portfolio.net_sharpe is not None

    # 事件流完整性
    assert not log.verify_chain()
    assert len(log.query("round_started")) == 1
    assert len(log.query("minimal_kernel_round")) == 1
"""
最小内核 + 组合层 PnL。
"""
from core.config import GLOBAL_KERNEL, GLOBAL_THRESHOLDS
from core.data import (
    SyntheticDataGenerator, SyntheticDataConfig, SignalConfig,
)
from core.backtest import PanelBuilder
from core.threshold_commit import ThresholdCommitter, ThresholdDerivation
from core.stats import SearchBatchCounter
from core.portfolio import PortfolioConfig, PortfolioBuilder
from core.event_log import EventLog, GLOBAL_EVENT_LOG
from main_tier.l0_governance import GovernanceLayer
from main_tier.l5_vag import VaGGate


def run_min_kernel(n_days: int = 1200, n_assets: int = 50,
                   verbose: bool = True) -> dict:
    """最小内核 + 组合层 PnL。"""
    # 数据
    config = SyntheticDataConfig(n_days=n_days, n_assets=n_assets)
    df = SyntheticDataGenerator(config).generate()
    panel = PanelBuilder().build(df)

    # L0
    gov = GovernanceLayer(GLOBAL_KERNEL, GLOBAL_THRESHOLDS)
    gov.start_round(budget_n=20, triggered_by="run_min_kernel")

    # 门控
    def portfolio_sharpe_fn(codes):
        if not codes:
            return 0.0
        config = PortfolioConfig(weighting="equal", cost_scenario="base")
        builder = PortfolioBuilder(panel, config)
        return builder.build(codes).net_sharpe

    gate = VaGGate(gov, portfolio_sharpe_fn)

    # 最小内核
    from ablation.minimal_kernel import MinimalKernel
    kernel = MinimalKernel(panel, GLOBAL_KERNEL)
    kernel.attach_gate(gate)
    result = kernel.run(round_idx=1)

    if verbose:
        print(f"=== 最小内核 ===")
        print(f"测试: {result.n_tested}, 准入: {result.n_admitted}")
        print(f"组合 Sharpe: {result.portfolio.net_sharpe:.3f}")
        print(f"最大回撤: {result.portfolio.max_drawdown:.3f}")
        print(f"总收益: {result.portfolio.total_return:.3f}")
        for k, v in result.portfolio_stress.items():
            print(f"  [{k}] Sharpe: {v.net_sharpe:.3f}")

    return {
        "kernel_result": result,
        "panel": panel,
        "gov": gov,
        "gate": gate,
    }


if __name__ == "__main__":
    run_min_kernel()
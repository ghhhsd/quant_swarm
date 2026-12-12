"""
最小内核 + 组合层 PnL。
"""
from typing import Optional

from quant_swarm.core.config import GLOBAL_KERNEL, GLOBAL_THRESHOLDS
from quant_swarm.core.data import (
    SyntheticDataGenerator, SyntheticDataConfig, SignalConfig, DataLayout,
)
from quant_swarm.core.backtest import PanelBuilder
from quant_swarm.core.threshold_commit import ThresholdCommitter, ThresholdDerivation
from quant_swarm.core.stats import SearchBatchCounter
from quant_swarm.core.portfolio import PortfolioConfig, PortfolioBuilder
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.main_tier.l5_vag import VaGGate


def run_min_kernel(n_days: int = 1200, n_assets: int = 50,
                   verbose: bool = True,
                   data_source: str = "synthetic",
                   layout: Optional[DataLayout] = None,
                   data_version_hash: Optional[str] = None,
                   base_source_id: Optional[str] = None,
                   *, event_log: SqliteEventLog) -> dict:
    """
    最小内核 + 组合层 PnL。

    data_source（v5.12）：
      - "synthetic"（默认）：合成数据，保持确定性、可重复（测试/离线）。
      - "l1_multi"：从 L1 六源真实数据加载（load_panel_multi_source），
        需先增量拉取数据落盘。无 L1 数据时抛错（不静默回退，避免环境相关行为）。
    layout：L1 数据布局（data_source="l1_multi" 时生效，默认 D:\\quant_data）。
    data_version_hash：回传 L1 数据版本哈希（供回测指纹/审计）。
    base_source_id：l1_multi 时覆盖基准源，默认 fused（30 只）；
        传 "fused_all" 可用 5,583 只全市场价量表（深度字段仅 30 只覆盖）。
    """


    if data_source == "l1_multi":
        from quant_swarm.orchestration.data_loading import load_panel_multi_source, DEFAULT_MULTI_SOURCE
        layout = layout or DataLayout()
        loaded = load_panel_multi_source(
            base_source_id=base_source_id or DEFAULT_MULTI_SOURCE["base"],
            aux_source_ids=list(DEFAULT_MULTI_SOURCE["aux"]),
            layout=layout,
            event_log=event_log,
        )
        panel = loaded.panel
        if data_version_hash is None:
            data_version_hash = loaded.data_version_hash
    elif data_source == "synthetic":
        config = SyntheticDataConfig(n_days=n_days, n_assets=n_assets)
        df = SyntheticDataGenerator(config).generate()
        panel = PanelBuilder().build(df)
    else:
        raise ValueError(
            f"未知 data_source: {data_source!r}（可选 'synthetic' / 'l1_multi'）"
        )

    # L0
    gov = GovernanceLayer(GLOBAL_KERNEL, GLOBAL_THRESHOLDS, event_log=event_log)
    gov.start_round(budget_n=20, triggered_by="run_min_kernel")

    # 门控
    def portfolio_sharpe_fn(codes):
        if not codes:
            return 0.0
        config = PortfolioConfig(weighting="equal", cost_scenario="base")
        builder = PortfolioBuilder(panel, config)
        return builder.build(codes).net_sharpe

    gate = VaGGate(gov, portfolio_sharpe_fn, event_log=event_log)

    # 最小内核
    from quant_swarm.ablation.minimal_kernel import MinimalKernel
    kernel = MinimalKernel(panel, GLOBAL_KERNEL, event_log=event_log)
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
        "data_source": data_source,
        "data_version_hash": data_version_hash,
        # v5.12 续：把最小内核产出的候选因子向上游传递，
        # 让 shadow/ablation 消费真实候选而非硬编码占位。
        "candidates": list(getattr(result, "candidates", [])),
    }


if __name__ == "__main__":
    from quant_swarm.core.event_log.bootstrap import create_event_log
    run_min_kernel(event_log=create_event_log())
"""v5.12 续：门控层适配真实数据稀疏上市（MinimalKernel / EconomicGate）。

根因：真实 30 只股票上市日不同，returns 矩阵早期行几乎全 NaN；
`0 * NaN = NaN` 经 `.sum(axis=1)` 会污染整条收益 → Sharpe=NaN。
修复：收益聚合改用 `np.nansum`、夏普改用 nan 变体（与 portfolio_builder 一致）。

本测试用"不同资产不同上市日"的稀疏面板，验证：
1. MinimalKernel 候选因子的 net_sharpe 全为有限值（不 NaN）。
2. EconomicGate 三档场景夏普全为有限值，stress_100 判定不因 NaN 失真。
"""
import numpy as np

from quant_swarm.core.backtest import PanelData
from quant_swarm.core.data import PanelBuilder
from quant_swarm.core.event_log import SqliteEventLog


def _make_sparse_listing_panel(n_days=200, n_assets=10, seed=7):
    from quant_swarm.core.data import generate_synthetic_data
    df = generate_synthetic_data(n_days, n_assets, seed=seed)
    panel = PanelBuilder().build(df)

    returns = panel.fields["returns"].copy()
    for a in range(n_assets):
        returns[: a * 10, a] = np.nan
    returns[0, :] = np.nan

    fields = dict(panel.fields)
    fields["returns"] = returns
    return PanelData(
        fields=fields, dates=panel.dates, assets=panel.assets,
        contract_hash=panel.contract_hash,
    )


def test_minimal_kernel_candidates_sharpe_finite():
    """稀疏上市下 MinimalKernel 候选因子的 net_sharpe 全为有限值。"""
    from quant_swarm.ablation.minimal_kernel import MinimalKernel
    from quant_swarm.core.config import GLOBAL_KERNEL

    panel = _make_sparse_listing_panel()
    log = SqliteEventLog(":memory:")

    from quant_swarm.main_tier.l0_governance import GovernanceLayer
    from quant_swarm.core.config import GLOBAL_THRESHOLDS
    from quant_swarm.main_tier.l5_vag import VaGGate
    from quant_swarm.core.portfolio import PortfolioConfig, PortfolioBuilder

    gov = GovernanceLayer(GLOBAL_KERNEL, GLOBAL_THRESHOLDS, event_log=log)
    gov.start_round(budget_n=10, triggered_by="test")

    def _sharpe(codes):
        if not codes:
            return 0.0
        b = PortfolioBuilder(panel, PortfolioConfig(weighting="equal"))
        return b.build(codes).net_sharpe

    gate = VaGGate(gov, _sharpe, event_log=log)
    kernel = MinimalKernel(panel, GLOBAL_KERNEL, event_log=log)
    kernel.attach_gate(gate)
    result = kernel.run(round_idx=1)

    assert result.n_tested > 0
    for c in result.candidates:
        assert np.isfinite(c["net_sharpe"]), \
            f"候选 {c['fid']} net_sharpe 为 NaN（稀疏上市未处理）"
    assert np.isfinite(result.portfolio.net_sharpe)


def test_economic_gate_sparse_scenario_sharpe_finite():
    """稀疏上市下 EconomicGate 三档场景夏普全为有限值。"""
    from quant_swarm.candidate_tier.c5_5_economic import EconomicGate

    panel = _make_sparse_listing_panel()
    log = SqliteEventLog(":memory:")
    gate = EconomicGate(panel, min_stress_sharpe=0.1,
                        min_sharpe_threshold=0.3, event_log=log)

    decision = gate.evaluate("f1", "ts_mean(returns, 20)")
    for name, sc in decision.scenario_sharpes.items():
        assert np.isfinite(sc.net_sharpe), \
            f"场景 {name} net_sharpe 为 NaN（稀疏上市未处理）"
        assert np.isfinite(sc.gross_sharpe)

    # stress_100 应 <= base（成本更高），判定不因 NaN 失真
    s_base = decision.scenario_sharpes["base"].net_sharpe
    s_100 = decision.scenario_sharpes["stress_100"].net_sharpe
    assert s_100 <= s_base

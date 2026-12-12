"""v5.12 续：真实数据稀疏上市下组合收益不 NaN。

根因：真实 30 只股票上市日不同，returns 矩阵早期行几乎全 NaN；
持仓为 0（空仓）时 `0 * NaN = NaN`，用 `.sum()` 聚合会把 NaN 传播到
整条组合收益 → Sharpe=NaN。修复：收益聚合改用 `np.nansum`（未上市资产
视为不贡献收益），`_sharpe` 改用 nan 变体防御残留 NaN。
"""
import numpy as np

from quant_swarm.core.backtest import PanelData
from quant_swarm.core.data import PanelBuilder
from quant_swarm.core.portfolio import PortfolioConfig, PortfolioBuilder


def _make_sparse_listing_panel(n_days=200, n_assets=10, seed=7):
    """构造"不同资产不同上市日"的面板：早期行部分资产 returns 为 NaN。"""
    from quant_swarm.core.data import generate_synthetic_data
    df = generate_synthetic_data(n_days, n_assets, seed=seed)
    panel = PanelBuilder().build(df)

    # 模拟稀疏上市：资产 i 在 [0, i*10) 行 returns 置 NaN（越晚上市越靠后）
    returns = panel.fields["returns"].copy()
    for a in range(n_assets):
        returns[: a * 10, a] = np.nan
    # 首行全 NaN（模拟最早的交易日所有资产都未上市/无前日）
    returns[0, :] = np.nan

    fields = dict(panel.fields)
    fields["returns"] = returns
    return PanelData(
        fields=fields, dates=panel.dates, assets=panel.assets,
        contract_hash=panel.contract_hash,
    )


def test_sparse_listing_portfolio_sharpe_not_nan():
    panel = _make_sparse_listing_panel()
    config = PortfolioConfig(weighting="equal")
    builder = PortfolioBuilder(panel, config)
    codes = ["ts_mean(returns, 20)", "1.0 / pe_ratio"]
    result = builder.build(codes)

    assert np.isfinite(result.net_sharpe), "稀疏上市下组合 Sharpe 不应为 NaN"
    assert np.isfinite(result.gross_sharpe)
    assert np.isfinite(result.total_return)
    # 收益序列里不应有 NaN（未上市资产已被 nansum 跳过）
    assert not np.isnan(result.net_returns).any()


def test_sparse_listing_early_rows_zero_not_nan():
    """早期全空仓行收益应为 0，而非 NaN 污染。"""
    panel = _make_sparse_listing_panel()
    config = PortfolioConfig(weighting="equal")
    builder = PortfolioBuilder(panel, config)
    result = builder.build(["ts_mean(returns, 20)"])
    # 首日之后（pos[:-1] 对齐 returns[1:]），早期空仓行收益为 0
    # 只要整条收益序列无 NaN 即证明修复生效
    assert not np.isnan(result.gross_returns).any()
    assert not np.isnan(result.net_returns).any()

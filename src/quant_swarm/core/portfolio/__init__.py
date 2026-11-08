"""
core.portfolio 包入口。

re-export 组合层的所有公开接口。
"""
from core.portfolio.config import PortfolioConfig, WeightingScheme
from core.portfolio.weighting import (
    WeightingSchemeImpl, compute_weights,
)
from core.portfolio.turnover import (
    TurnoverBreakdown, compute_turnover,
)
from core.portfolio.result import (
    PortfolioResult, BatchPortfolioSummary,
)
from core.portfolio.portfolio_builder import PortfolioBuilder
from core.portfolio.batch_pnl import BatchPortfolioBuilder

__all__ = [
    "PortfolioConfig", "WeightingScheme",
    "WeightingSchemeImpl", "compute_weights",
    "TurnoverBreakdown", "compute_turnover",
    "PortfolioResult", "BatchPortfolioSummary",
    "PortfolioBuilder", "BatchPortfolioBuilder",
]
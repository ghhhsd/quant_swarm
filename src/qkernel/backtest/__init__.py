"""
core.backtest 包入口。

re-export 向量化回测的所有公开接口。
"""
from qkernel.backtest.panel import Panel, PanelData
from qkernel.backtest.factor_eval import FactorEvaluator
from qkernel.backtest.positions import PositionBuilder
from qkernel.backtest.result import FactorBacktestResult, BatchBacktestResult
from qkernel.backtest.batch_backtest import BatchBacktester
from qkernel.backtest.oos_slice import OOSBatch, generate_oos_batches
from qkernel.backtest.tradable import (
    build_tradable_mask, ensure_tradable_mask, apply_mask_to_positions,
)
from qkernel.backtest.neutralize import (
    industry_neutralize, industry_neutralize_batch,
)

__all__ = [
    "Panel", "PanelData",
    "FactorEvaluator",
    "PositionBuilder",
    "FactorBacktestResult", "BatchBacktestResult",
    "BatchBacktester",
    "OOSBatch", "generate_oos_batches",
    "build_tradable_mask", "ensure_tradable_mask", "apply_mask_to_positions",
    "industry_neutralize", "industry_neutralize_batch",
]
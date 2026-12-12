"""
core.backtest 包入口。

re-export 向量化回测的所有公开接口。
"""
from quant_swarm.core.backtest.panel import Panel, PanelData
from quant_swarm.core.backtest.factor_eval import FactorEvaluator
from quant_swarm.core.backtest.positions import PositionBuilder
from quant_swarm.core.backtest.result import FactorBacktestResult, BatchBacktestResult
from quant_swarm.core.backtest.batch_backtest import BatchBacktester
from quant_swarm.core.backtest.oos_slice import OOSBatch, generate_oos_batches
from quant_swarm.core.backtest.tradable import (
    build_tradable_mask, ensure_tradable_mask, apply_mask_to_positions,
)
from quant_swarm.core.backtest.neutralize import (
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
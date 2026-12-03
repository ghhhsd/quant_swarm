"""
core.backtest 包入口。

re-export 向量化回测的所有公开接口。
"""
from quant_swarm.core.backtest.panel import PanelData, PanelBuilder
from quant_swarm.core.backtest.factor_eval import FactorEvaluator
from quant_swarm.core.backtest.positions import PositionBuilder
from quant_swarm.core.backtest.result import FactorBacktestResult, BatchBacktestResult
from quant_swarm.core.backtest.batch_backtest import BatchBacktester
from quant_swarm.core.backtest.oos_slice import OOSBatch, generate_oos_batches

__all__ = [
    "PanelData", "PanelBuilder",
    "FactorEvaluator",
    "PositionBuilder",
    "FactorBacktestResult", "BatchBacktestResult",
    "BatchBacktester",
    "OOSBatch", "generate_oos_batches",
]
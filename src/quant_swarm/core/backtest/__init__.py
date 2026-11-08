"""
core.backtest 包入口。

re-export 向量化回测的所有公开接口。
"""
from core.backtest.panel import PanelData, PanelBuilder
from core.backtest.factor_eval import FactorEvaluator
from core.backtest.positions import PositionBuilder
from core.backtest.result import FactorBacktestResult, BatchBacktestResult
from core.backtest.batch_backtest import BatchBacktester
from core.backtest.oos_slice import OOSBatch, generate_oos_batches

__all__ = [
    "PanelData", "PanelBuilder",
    "FactorEvaluator",
    "PositionBuilder",
    "FactorBacktestResult", "BatchBacktestResult",
    "BatchBacktester",
    "OOSBatch", "generate_oos_batches",
]
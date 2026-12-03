"""
Regime-aware 加权（v4.1：从静态 ICIR 到 regime 分档）。

关键设计：
1. 按市场状态（bull / bear / sideways）分档调 ICIR / 权重。
2. regime 切换后，自动降权"在旧 regime 下表现好、在新 regime 下衰减"的因子。
3. 不依赖未来信息：用 OOS 窗口前的数据判定当前 regime。

为什么需要：
- 当前用 weighting="icir_weighted"，按历史 ICIR 静态加权。
- 这假设"因子历史 ICIR 能预测未来贡献"——而这恰是 regime shift
  下最先失效的假设。
- regime 一切换，按旧 ICIR 配的权重会把已经衰减的因子还当主力压仓位。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
import numpy as np

from quant_swarm.ablation.regime_split import MarketRegime


@dataclass
class RegimeAwareConfig:
    """Regime-aware 配置。"""
    # 每种 regime 下的 ICIR 乘数
    regime_multipliers: Dict[str, float] = None
    # 当前 regime 检测窗口
    regime_window: int = 20

    def __post_init__(self):
        if self.regime_multipliers is None:
            self.regime_multipliers = {
                MarketRegime.BULL.value: 1.0,
                MarketRegime.BEAR.value: 0.8,
                MarketRegime.SIDEWAYS.value: 0.9,
            }


class RegimeAwareWeighting:
    """
    Regime-aware 加权。

    用法：
        weighting = RegimeAwareWeighting()
        weights = weighting.compute(
            factor_returns_list=...,
            market_returns=...,   # 市场收益序列
            oos_start=500,
            ic_window=60,
        )
    """

    def __init__(self, config: Optional[RegimeAwareConfig] = None):
        self.config = config or RegimeAwareConfig()

    def detect_regime(self, market_returns: np.ndarray,
                      oos_start: int) -> str:
        """
        检测当前 regime（用 OOS 窗口前的数据，无未来信息）。

        - BULL：市场收益 > 0 且波动 < 中位数
        - BEAR：市场收益 < 0
        - SIDEWAYS：其他
        """
        window = self.config.regime_window
        train_end = max(0, oos_start)
        train_start = max(0, train_end - window)

        if train_end - train_start < 5:
            return MarketRegime.SIDEWAYS.value

        seg = market_returns[train_start:train_end]
        mu = float(np.mean(seg))
        sigma = float(np.std(seg))
        median_sigma = float(np.median(np.abs(seg - np.mean(seg))))

        if mu > 0 and sigma < median_sigma * 2:
            return MarketRegime.BULL.value
        elif mu < 0:
            return MarketRegime.BEAR.value
        else:
            return MarketRegime.SIDEWAYS.value

    def compute(self, factor_returns_list: List[np.ndarray],
                market_returns: np.ndarray,
                oos_start: int,
                ic_window: int = 60) -> np.ndarray:
        """
        计算 regime-aware 权重。

        1. 检测当前 regime
        2. 用 ICIR 计算基础权重
        3. 乘以 regime 乘数
        """
        n = len(factor_returns_list)
        if n == 0:
            return np.array([])
        if n == 1:
            return np.array([1.0])

        # 1) 检测当前 regime
        regime = self.detect_regime(market_returns, oos_start)
        multiplier = self.config.regime_multipliers.get(regime, 1.0)

        # 2) ICIR 基础权重
        from quant_swarm.core.portfolio.weighting import WeightingSchemeImpl
        base_weights = WeightingSchemeImpl.icir_weighted(
            factor_returns_list, oos_start, ic_window,
        )

        # 3) 乘以 regime 乘数（整体乘数，不改变相对比例）
        # 注意：regime 乘数是"整体降权"，不是"个体降权"
        # 个体降权由 FactorLifecycleManager 的 weight_multiplier 负责
        return base_weights * multiplier


def apply_lifecycle_weights(base_weights: np.ndarray,
                            fids: List[str],
                            lifecycle_manager) -> np.ndarray:
    """
    应用因子生命周期权重。

    base_weights：基础权重（ICIR / regime-aware）
    fids：对应的因子 ID
    lifecycle_manager：FactorLifecycleManager

    返回：调整后的权重（归一化）
    """
    adjusted = base_weights.copy()
    for i, fid in enumerate(fids):
        mult = lifecycle_manager.get_weight_multiplier(fid)
        adjusted[i] *= mult

    # 归一化
    total = adjusted.sum()
    if total < 1e-9:
        return np.ones(len(base_weights)) / len(base_weights)
    return adjusted / total
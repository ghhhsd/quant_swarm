"""
特征库（硬编码白名单）。

关键设计：
1. 特征构造是确定性的，不经 LLM。
2. LLM 只能"选择"和"组合"特征，不能"发明"特征。
3. 特征库扩展走人工审批（类似不变核心流程）。
4. 每个特征有：名称、类型、依赖字段、计算函数、描述。
"""
from dataclasses import dataclass
from typing import Dict, Callable
import numpy as np


@dataclass(frozen=True)
class FeatureSpec:
    """特征规格。"""
    name: str
    feature_type: str
    input_fields: tuple
    compute_fn: Callable
    description: str
    requires_intraday: bool = False


# =============================================================================
# 特征计算函数（纯 NumPy，确定性）
# =============================================================================

def _ts_skew(x: np.ndarray, w: int) -> np.ndarray:
    from scipy import stats as scipy_stats
    out = np.full_like(x, np.nan, dtype=float)
    for t in range(w, len(x)):
        out[t] = scipy_stats.skew(x[t - w:t], axis=0, nan_policy="omit")
    return out


def _ts_kurt(x: np.ndarray, w: int) -> np.ndarray:
    from scipy import stats as scipy_stats
    out = np.full_like(x, np.nan, dtype=float)
    for t in range(w, len(x)):
        out[t] = scipy_stats.kurtosis(x[t - w:t], axis=0, nan_policy="omit")
    return out


def _ema(x: np.ndarray, span: int) -> np.ndarray:
    alpha = 2.0 / (span + 1)
    out = np.full_like(x, np.nan, dtype=float)
    out[0] = x[0]
    for t in range(1, len(x)):
        out[t] = alpha * x[t] + (1 - alpha) * out[t - 1]
    return out


def _vwap_deviation(close: np.ndarray, volume: np.ndarray,
                    w: int = 20) -> np.ndarray:
    vwap = np.full_like(close, np.nan, dtype=float)
    for t in range(w, len(close)):
        vol_slice = volume[t - w:t]
        close_slice = close[t - w:t]
        total_vol = np.nansum(vol_slice, axis=0) + 1e-9
        vwap[t] = np.nansum(close_slice * vol_slice, axis=0) / total_vol
    return (close - vwap) / (vwap + 1e-9)


def _amihud(returns: np.ndarray, volume: np.ndarray,
            close: np.ndarray) -> np.ndarray:
    dollar_volume = volume * close + 1e-9
    return np.abs(returns) / dollar_volume


def _oib_proxy(returns: np.ndarray, volume: np.ndarray) -> np.ndarray:
    up_vol = np.where(returns > 0, volume, 0.0)
    down_vol = np.where(returns < 0, volume, 0.0)
    return (up_vol - down_vol) / (up_vol + down_vol + 1e-9)


def _turnover_acceleration(turnover: np.ndarray, short_w: int = 5,
                           long_w: int = 60) -> np.ndarray:
    short = np.full_like(turnover, np.nan, dtype=float)
    long_ = np.full_like(turnover, np.nan, dtype=float)
    for t in range(short_w, len(turnover)):
        short[t] = np.nanmean(turnover[t - short_w:t], axis=0)
    for t in range(long_w, len(turnover)):
        long_[t] = np.nanmean(turnover[t - long_w:t], axis=0)
    return short / (long_ + 1e-9)


# =============================================================================
# 特征库（白名单，硬编码）
# =============================================================================

FEATURE_LIBRARY: Dict[str, FeatureSpec] = {
    # --- 高阶矩 ---
    "skewness_20": FeatureSpec(
        name="skewness_20",
        feature_type="higher_moment",
        input_fields=("returns",),
        compute_fn=lambda panel: _ts_skew(panel["returns"], 20),
        description="20 日滚动偏度",
    ),
    "skewness_60": FeatureSpec(
        name="skewness_60",
        feature_type="higher_moment",
        input_fields=("returns",),
        compute_fn=lambda panel: _ts_skew(panel["returns"], 60),
        description="60 日滚动偏度",
    ),
    "kurtosis_20": FeatureSpec(
        name="kurtosis_20",
        feature_type="higher_moment",
        input_fields=("returns",),
        compute_fn=lambda panel: _ts_kurt(panel["returns"], 20),
        description="20 日滚动峰度",
    ),
    # --- 微观结构 ---
    "vwap_deviation_20": FeatureSpec(
        name="vwap_deviation_20",
        feature_type="microstructure",
        input_fields=("close", "volume"),
        compute_fn=lambda panel: _vwap_deviation(
            panel["close"], panel["volume"], 20),
        description="20 日 VWAP 偏离度",
    ),
    "oib_proxy": FeatureSpec(
        name="oib_proxy",
        feature_type="microstructure",
        input_fields=("returns", "volume"),
        compute_fn=lambda panel: _oib_proxy(
            panel["returns"], panel["volume"]),
        description="订单不平衡度代理",
    ),
    # --- 流动性 ---
    "amihud": FeatureSpec(
        name="amihud",
        feature_type="liquidity",
        input_fields=("returns", "volume", "close"),
        compute_fn=lambda panel: _amihud(
            panel["returns"], panel["volume"], panel["close"]),
        description="Amihud 非流动性",
    ),
    "turnover_acceleration": FeatureSpec(
        name="turnover_acceleration",
        feature_type="liquidity",
        input_fields=("turnover",),
        compute_fn=lambda panel: _turnover_acceleration(panel["turnover"]),
        description="换手加速（5日/60日）",
    ),
    # --- 趋势 ---
    "ema_20": FeatureSpec(
        name="ema_20",
        feature_type="trend",
        input_fields=("close",),
        compute_fn=lambda panel: _ema(panel["close"], 20),
        description="20 日 EMA",
    ),
    "ema_60": FeatureSpec(
        name="ema_60",
        feature_type="trend",
        input_fields=("close",),
        compute_fn=lambda panel: _ema(panel["close"], 60),
        description="60 日 EMA",
    ),
}


FEATURE_NAMES = set(FEATURE_LIBRARY.keys())
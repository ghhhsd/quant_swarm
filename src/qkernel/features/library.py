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


def _cross_sectional_rank(x: np.ndarray, w: int = 60) -> np.ndarray:
    """滚动横截面分位（0~1，跨资产归一化）。"""
    out = np.full_like(x, np.nan, dtype=float)
    T, A = x.shape
    for t in range(w, T):
        row = x[t]
        valid = ~np.isnan(row)
        if valid.sum() < 2:
            continue
        ranks = np.empty(A, dtype=float)
        ranks[~valid] = np.nan
        ranks[valid] = (
            np.argsort(np.argsort(row[valid]))
            / (valid.sum() - 1)
        )
        out[t] = ranks
    return out


def _ts_mean(x: np.ndarray, w: int) -> np.ndarray:
    """滚动时间均值（跨资产无关，逐资产）。"""
    out = np.full_like(x, np.nan, dtype=float)
    for t in range(w, len(x)):
        out[t] = np.nanmean(x[t - w:t], axis=0)
    return out


def _capital_flow_intensity(net_flow: np.ndarray, market_cap: np.ndarray,
                            w: int = 20) -> np.ndarray:
    """资金流强度 = 滚动净流入 / 市值。"""
    if net_flow.size == 0 or market_cap.size == 0:
        return np.full_like(net_flow, np.nan, dtype=float)
    flow_ma = _ts_mean(net_flow, w)
    return flow_ma / (market_cap + 1e-9)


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
    # --- 估值（valuation） ---
    "pb_rank_60": FeatureSpec(
        name="pb_rank_60",
        feature_type="valuation",
        input_fields=("pb_ratio",),
        compute_fn=lambda panel: _cross_sectional_rank(panel["pb_ratio"], 60),
        description="60 日横截面市净率分位（价值因子）",
    ),
    "pe_rank_60": FeatureSpec(
        name="pe_rank_60",
        feature_type="valuation",
        input_fields=("pe_ratio",),
        compute_fn=lambda panel: _cross_sectional_rank(panel["pe_ratio"], 60),
        description="60 日横截面市盈率分位（价值因子）",
    ),
    "dividend_yield_rank": FeatureSpec(
        name="dividend_yield_rank",
        feature_type="valuation",
        input_fields=("dividend_yield",),
        compute_fn=lambda panel: _cross_sectional_rank(
            panel["dividend_yield"], 60),
        description="60 日横截面股息率分位（红利因子）",
    ),
    # --- 财报（fundamental） ---
    "roe_rank_60": FeatureSpec(
        name="roe_rank_60",
        feature_type="fundamental",
        input_fields=("roe",),
        compute_fn=lambda panel: _cross_sectional_rank(panel["roe"], 60),
        description="60 日横截面 ROE 分位（质量因子）",
    ),
    "gross_margin_rank_60": FeatureSpec(
        name="gross_margin_rank_60",
        feature_type="fundamental",
        input_fields=("gross_margin",),
        compute_fn=lambda panel: _cross_sectional_rank(
            panel["gross_margin"], 60),
        description="60 日横截面毛利率分位（质量因子）",
    ),
    "revenue_growth_rank_60": FeatureSpec(
        name="revenue_growth_rank_60",
        feature_type="fundamental",
        input_fields=("yoy_revenue_growth",),
        compute_fn=lambda panel: _cross_sectional_rank(
            panel["yoy_revenue_growth"], 60),
        description="60 日横截面营收增速分位（成长因子）",
    ),
    # --- 资金流（capital_flow） ---
    "northbound_flow_intensity": FeatureSpec(
        name="northbound_flow_intensity",
        feature_type="capital_flow",
        input_fields=("northbound_net_flow", "market_cap"),
        compute_fn=lambda panel: _capital_flow_intensity(
            panel["northbound_net_flow"], panel["market_cap"], 20),
        description="北向资金净流入强度（20 日均值/市值）",
    ),
    "main_flow_intensity": FeatureSpec(
        name="main_flow_intensity",
        feature_type="capital_flow",
        input_fields=("main_net_inflow", "market_cap"),
        compute_fn=lambda panel: _capital_flow_intensity(
            panel["main_net_inflow"], panel["market_cap"], 20),
        description="主力资金净流入强度（20 日均值/市值）",
    ),
}


# 废弃因子：依赖的字段无任何数据源可提供，永久为空，对应因子永远算出 NaN。
# 保留在库中仅作占位/留痕，不应被新策略选用。
# 与 contract.DEFAULT_DATA_CONTRACT 中 required=False 但无数据源的字段对应。
# v6.23 M4：dividend_yield_rank 已复活（股息率数据源接入），移出废弃集；
# northbound_flow_intensity 仍废弃（北向资金个股级无免费源）。
DEPRECATED_FEATURES = frozenset({
    "northbound_flow_intensity",
})


FEATURE_NAMES = set(FEATURE_LIBRARY.keys())
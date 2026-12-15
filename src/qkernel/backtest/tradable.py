"""
可交易性掩码（v6.23 M1：零新增数据源）。

关键设计：
1. 从面板已有字段推导每个 (date, asset) 是否「可交易」，产出 (T, A) 布尔掩码。
2. 目的：消除回测中「在涨跌停/停牌/无数据日错误成交」的可交易性偏差——
   这是幸存者偏差之外，另一类让回测收益虚高的静默误差。
3. 纯逻辑、零新增数据源，只依赖 close / pre_close / high / low / volume。

推导规则（按严格程度递增）：
- 无数据日：当日 close 为 NaN → 不可交易（新股未上市 / 已退市 / 数据缺失）。
- 停牌日：当日 volume 为 NaN 或 0 且 close 无有效变动 → 不可交易。
- 涨跌停日：A 股 ±10%（ST ±5%）封板时无法按收盘价成交，需屏蔽。
  判断：high == low（一字板）且相对 pre_close 触及涨停/跌停幅度。
- 一字板（开盘即封死）：high == low 且 |close/pre_close - 1| 触及阈值。

v1 采用保守策略：仅屏蔽「无数据 + 一字板」两类最确定的不可交易情形，
避免用不完整字段过度屏蔽（字段缺失时宁可保留，由上层数据质量保证）。
"""
from typing import Optional
import numpy as np

from quant_panel import Panel


# A 股主板涨跌停幅度（ST 股 5% 留作后续扩展）
_LIMIT_PCT = 0.10
# 判定涨跌停的容差（浮点）
_LIMIT_TOL = 0.001


def build_tradable_mask(panel: Panel) -> np.ndarray:
    """
    从面板构建可交易性掩码。

    返回 (T, A) 布尔数组：True=可交易，False=不可交易。
    """
    T, A = panel.shape()
    if T == 0 or A == 0:
        return np.zeros((T, A), dtype=bool)

    close = panel.fields.get("close")
    if close is None:
        # 无 close 字段时无法判断，全可交易（由上层保证数据质量）
        return np.ones((T, A), dtype=bool)

    mask = np.ones((T, A), dtype=bool)

    # 规则 1：无数据日（close NaN）不可交易
    mask &= ~np.isnan(close)

    # 规则 2：一字板（high == low 且触及涨跌停）
    high = panel.fields.get("high")
    low = panel.fields.get("low")
    pre_close = panel.fields.get("pre_close")
    if high is not None and low is not None and pre_close is not None:
        one_word = _is_one_word_limit(close, high, low, pre_close)
        mask &= ~one_word

    # 规则 3：停牌日（volume 为 NaN 或 0，且无涨跌停一字板情形已排除）
    volume = panel.fields.get("volume")
    if volume is not None:
        suspended = np.isnan(volume) | (volume == 0.0)
        mask &= ~suspended

    return mask


def ensure_tradable_mask(panel: Panel) -> Panel:
    """幂等填充可交易性掩码（研究侧撮合假设，产物不固化）。"""
    if panel.tradable_mask is None:
        panel.tradable_mask = build_tradable_mask(panel)
    return panel


def _is_one_word_limit(
    close: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    pre_close: np.ndarray,
) -> np.ndarray:
    """
    判断一字板（开盘即封死，high == low）。

    涨停一字板：high == low 且 close/pre_close - 1 ≈ +limit
    跌停一字板：high == low 且 close/pre_close - 1 ≈ -limit
    """
    high_eq_low = np.isclose(high, low, atol=1e-12, rtol=0.0)
    pct = close / np.where(pre_close != 0, pre_close, np.nan) - 1.0
    limit_up = np.isclose(pct, _LIMIT_PCT, atol=_LIMIT_TOL)
    limit_down = np.isclose(pct, -_LIMIT_PCT, atol=_LIMIT_TOL)
    return high_eq_low & (limit_up | limit_down)


def apply_mask_to_positions(
    positions: np.ndarray, mask: np.ndarray,
) -> np.ndarray:
    """
    把不可交易日的持仓置 0。

    positions: (T, A) 或 (N, T, A)
    mask: (T, A)
    """
    positions = np.asarray(positions, dtype=float)
    mask = np.asarray(mask, dtype=bool)
    if positions.ndim == 2:
        return positions * mask
    if positions.ndim == 3:
        return positions * mask[None, :, :]
    raise ValueError(f"positions 维度 {positions.ndim} 不支持（需 2 或 3）")

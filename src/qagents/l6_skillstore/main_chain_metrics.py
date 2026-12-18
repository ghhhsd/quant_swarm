"""主链 L4 真实指标口径（Q120 修复 R1/R2）。

问题（台账 Q119 取证）：主链 `_compute_metrics` 用 `ic = nanmean(arr - rowmean)`
恒等零，`sharpe = ic*3` 也是零；`_l5_vag_gate` 又把二维因子值当 `net_returns`
喂统计门，`fwd_returns=None` 令分层/经济门跳过——即门控在判假指标。

修复思路（本模块）：复用治理旁路 `oos_metrics.py` 已验证的真实纯函数，为
主链产出「真实组合收益序列 + 真实前瞻收益矩阵 + 真实 IC」。严格守卫：

- 只有 **真实正价格 close**（全有限、全正、二维、与因子值同形）才启用真实
  口径；合成测试的伪 close（`rng.normal(0,0.01)` 含负值）一律返回 None，
  主链回退旧路径，保证既有测试/重放零行为变更。
- 纯函数：numpy 进 / `MainChainMetrics` 出；不写事件、不改 verdict 记账时机、
  不碰 effect_key（replay 语义原样）。
- 前瞻收益口径与分层回测一致：`fwd[t] = close[t+1]/close[t]-1`。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:  # pragma: no cover
    from qpanel import Panel

from qpanel.tristate import is_some
from qagents.l6_skillstore.oos_metrics import (
    forward_returns_from_close,
    rank_ic_series,
)
from qkernel.backtest import PositionBuilder


class MainChainMetricsError(ValueError):
    """输入不可用（不静默吞掉，由调用方决定是否回退旧路径）。"""


@dataclass(frozen=True)
class MainChainMetrics:
    """主链真实指标：既有标量，也有喂门控的真实序列。"""

    oos_sharpe: float        # 逐 OOS 窗组合收益年化 Sharpe 的均值
    oos_ic: float            # 逐 OOS 窗截面 rank IC 跨窗均值（无有效值为 0.0）
    net_returns: np.ndarray  # (T,) 多空组合每日收益，喂 net_returns/factor_returns
    fwd_returns: np.ndarray  # (T, A) 前瞻收益，喂 fwd_returns 让分层门生效
    factor_values: np.ndarray  # (T, A) 因子值矩阵
    n_obs: int


def _is_real_price_panel(close: np.ndarray, factor_values: np.ndarray) -> bool:
    """真实价格守卫：有限值全为正、覆盖率足够、二维、形状与因子值一致。

    真实 fused 面板 close 是后复权正价格，但停牌/无数据日产生 NaN（实测
    2024-2025 fused_all 覆盖率 96.14%，有限值 min>0）→ 允许少量 NaN，只要求
    「有限值全正 + 覆盖率达标」。合成测试面板 close 来自 `rng.normal(0,0.01)`，
    约半数有限值为负 → 拒绝。

    `min_finite_ratio` 设为 0.5：既容纳真实面板稀疏日，又挡住含大量负值的伪
    价格；负值判据独立于覆盖率，任何有限值 <= 0 都直接拒绝。
    """
    min_finite_ratio = 0.5
    if close.ndim != 2 or close.shape != factor_values.shape:
        return False
    if close.size == 0 or factor_values.shape[0] < 2:
        return False
    finite = np.isfinite(close)
    if float(finite.mean()) < min_finite_ratio:
        return False
    finite_vals = close[finite]
    # 任何有限值非正 → 伪价格（合成 normal 面板命中）；真实正价格不会。
    if finite_vals.size == 0 or bool(np.any(finite_vals <= 0)):
        return False
    return True


def _oos_sharpe_from_returns(port_returns: np.ndarray,
                             train_window: int, oos_window: int,
                             step: int) -> float:
    """逐 walk-forward OOS 窗算组合收益年化 Sharpe，取均值。"""
    from qagents.l5_vag.oos import walk_forward_split

    windows = walk_forward_split(
        len(port_returns), train_window=train_window,
        oos_window=oos_window, step=step,
    )
    sharpes = []
    for w in windows:
        seg = port_returns[w.oos_start:w.oos_end]
        seg = seg[np.isfinite(seg)]
        if seg.size < 2:
            continue
        sigma = float(np.std(seg))
        if sigma < 1e-9:
            continue
        sharpes.append(float(np.mean(seg)) / sigma * np.sqrt(252.0))
    return float(np.mean(sharpes)) if sharpes else 0.0


def _oos_rank_ic(factor_values: np.ndarray, fwd_returns: np.ndarray,
                 train_window: int, oos_window: int, step: int) -> float:
    """逐 OOS 窗截面 rank IC 的跨窗均值；无有效值返回 0.0（不喂 None）。"""
    from qagents.l5_vag.oos import walk_forward_split

    ic_series = rank_ic_series(factor_values, fwd_returns)
    windows = walk_forward_split(
        factor_values.shape[0], train_window=train_window,
        oos_window=oos_window, step=step,
    )
    per_window = []
    for w in windows:
        seg = ic_series[w.oos_start:w.oos_end]
        seg = seg[np.isfinite(seg)]
        if seg.size:
            per_window.append(float(np.mean(seg)))
    return float(np.mean(per_window)) if per_window else 0.0


def compute_main_chain_metrics(
    *,
    factor_values: np.ndarray,
    panel: "Panel",
    train_window: int = 500,
    oos_window: int = 252,
    step: int = 63,
    long_threshold: float = 1.0,
    short_threshold: float = -1.0,
) -> Optional[MainChainMetrics]:
    """真实面板 → 主链真实指标；守卫失败返回 None（调用方回退旧路径）。

    - None 是「数据不可用」的显式信号，不抛异常、不静默喂 0；
    - 多空组合收益 `net_returns[t] = Σ_a positions[t,a] * fwd[t,a]`，与
      治理旁路 `oos_metrics_from_arrays` 同口径；
    - 不做任何记账/写事件，纯计算。
    """
    fv = np.asarray(factor_values, dtype=float)
    close_ts = panel.get_tri("close")
    if not is_some(close_ts):
        return None
    close = np.asarray(close_ts.value, dtype=float)
    if not _is_real_price_panel(close, fv):
        return None

    fwd = forward_returns_from_close(close)
    positions = PositionBuilder(
        long_threshold=long_threshold, short_threshold=short_threshold,
    ).build(fv)
    net_returns = np.nansum(positions * fwd, axis=1)

    oos_sharpe = _oos_sharpe_from_returns(
        net_returns, train_window, oos_window, step)
    oos_ic = _oos_rank_ic(fv, fwd, train_window, oos_window, step)
    return MainChainMetrics(
        oos_sharpe=oos_sharpe,
        oos_ic=oos_ic,
        net_returns=net_returns,
        fwd_returns=fwd,
        factor_values=fv,
        n_obs=int(fv.shape[0]),
    )


__all__ = [
    "MainChainMetrics", "MainChainMetricsError",
    "compute_main_chain_metrics", "_is_real_price_panel",
]

"""治理专用 OOS 指标旁路（Q111）。

用途：为 Q109/Q110 的 ``factor_oos_observation`` 事件提供**真实**的样本外
指标（oos_sharpe / oos_ic），供生命周期治理入口 ``lifecycle_review`` 判衰减。

设计红线（与 VAG 核心口径严格隔离）：
- 本模块是**只读旁路**：只读面板 + 已晋升因子的 expression，产出指标标量，
  不写 ``VAG_DECISION``、不改 trial verdict、不改 effect_key、不触发 replay
  指纹重算。VAG 的 ``mean_oos_sharpe`` 仍走原有 walk-forward 通道。
- IC 口径与 VAG 叙事层的 ``_compute_ic_series``（全样本、不落事件）不同：这里
  在 walk-forward 的**每个 OOS 窗**算截面 rank IC，对齐分层回测的
  ``fwd_returns[t] = close[t+1]/close[t]-1``（t 时刻因子预测 t→t+1 收益）。
- 焦点是"数据可判"而非"复用 VAG 判定"：指标喂进 Q110 就绪守卫，缺数据返回
  ``oos_ic=None``，绝不用 0 顶替（避免全池误判 WATCH）。

全部计算函数纯函数化（numpy 矩阵进 / OOSMetrics 出），便于负向对照。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, TYPE_CHECKING

import numpy as np
from scipy import stats as scipy_stats

if TYPE_CHECKING:  # pragma: no cover
    from qpanel import Panel

from qpanel.tristate import is_some
from qagents.l5_vag.oos import OOSWindow, walk_forward_split
from qkernel.backtest import FactorEvaluator, PositionBuilder


class OOSMetricsError(ValueError):
    """观察数据不可用（字段缺失 / 因子求值失败 / 面板无有效行）。不由旁路静默吞掉。"""


@dataclass(frozen=True)
class OOSMetrics:
    """单因子在 walk-forward OOS 窗上的真实指标。"""

    fid: str
    oos_sharpe: float
    oos_ic: Optional[float]
    n_windows: int
    window_start: str
    window_end: str
    panel_fingerprint: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "fid": self.fid,
            "oos_sharpe": self.oos_sharpe,
            "oos_ic": self.oos_ic,
            "n_windows": self.n_windows,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "panel_fingerprint": self.panel_fingerprint,
        }


def forward_returns_from_close(close: np.ndarray,
                               horizon: int = 1) -> np.ndarray:
    """从 close (T, A) 构造前瞻收益 (T, A)。

    ``fwd[t] = close[t+h] / close[t] - 1``；末尾 ``h`` 行无未来数据填 NaN。
    与分层回测 ``LayeredBacktestChecker.check`` 的 ``fr[t+1]`` 对齐口径一致。
    """
    arr = np.asarray(close, dtype=float)
    if arr.ndim != 2:
        raise OOSMetricsError(f"close 必须是二维 (T, A)，实际 ndim={arr.ndim}")
    if horizon < 1:
        raise OOSMetricsError(f"horizon 必须 >= 1，实际 {horizon}")
    fwd = np.full_like(arr, np.nan)
    if arr.shape[0] > horizon:
        with np.errstate(divide="ignore", invalid="ignore"):
            fwd[:-horizon] = arr[horizon:] / arr[:-horizon] - 1.0
    return fwd


def rank_ic_series(factor_values: np.ndarray,
                   fwd_returns: np.ndarray) -> np.ndarray:
    """逐期截面 Spearman rank IC，返回长度 T 的序列（无效期为 NaN）。

    负向对照：因子与收益无截面区分度（行内全等）时 IC 为 NaN，不会伪造 0。
    """
    fv = np.asarray(factor_values, dtype=float)
    fr = np.asarray(fwd_returns, dtype=float)
    if fv.shape != fr.shape:
        raise OOSMetricsError(
            f"因子与收益形状不一致: {fv.shape} vs {fr.shape}")
    t_n = fv.shape[0]
    out = np.full(t_n, np.nan)
    for t in range(t_n):
        row_f, row_r = fv[t], fr[t]
        valid = np.isfinite(row_f) & np.isfinite(row_r)
        if valid.sum() < 3:
            continue
        a, b = row_f[valid], row_r[valid]
        if np.std(a) < 1e-12 or np.std(b) < 1e-12:
            continue
        try:
            out[t] = float(scipy_stats.spearmanr(a, b).statistic)
        except Exception:
            continue
    return out


def _window_sharpe(returns: np.ndarray, window: OOSWindow) -> float:
    """单窗组合收益的年化 Sharpe（与 rolling_oos_sharpes 同口径）。"""
    seg = returns[window.oos_start:window.oos_end]
    seg = seg[np.isfinite(seg)]
    if seg.size < 2:
        return 0.0
    sigma = float(np.std(seg))
    if sigma < 1e-9:
        return 0.0
    return float(np.mean(seg) / sigma * np.sqrt(252))


def oos_metrics_from_arrays(
    *,
    fid: str,
    factor_values: np.ndarray,
    fwd_returns: np.ndarray,
    panel_fingerprint: str,
    window_start: str,
    window_end: str,
    train_window: int = 500,
    oos_window: int = 252,
    step: int = 63,
    long_threshold: float = 1.0,
    short_threshold: float = -1.0,
) -> OOSMetrics:
    """核心纯函数：因子矩阵 + 前瞻收益矩阵 → 真实 OOS 指标。

    - oos_sharpe：每期截面 zscore → 多空持仓 → 组合收益，逐 OOS 窗年化
      Sharpe，取所有窗均值（与 rolling_oos_sharpes 同口径）。
    - oos_ic：逐 OOS 窗截面 rank IC 均值，再跨窗取均值；无有效 IC 时返回
      None（数据源未就绪，绝不喂 0）。
    """
    fv = np.asarray(factor_values, dtype=float)
    fr = np.asarray(fwd_returns, dtype=float)
    if fv.ndim != 2 or fr.ndim != 2:
        raise OOSMetricsError("因子矩阵与前瞻收益矩阵必须都是二维")
    if fv.shape != fr.shape:
        raise OOSMetricsError(
            f"因子与收益形状不一致: {fv.shape} vs {fr.shape}")
    n_obs = fv.shape[0]
    if n_obs < 2:
        raise OOSMetricsError(f"样本不足: n_obs={n_obs}")

    windows = walk_forward_split(
        n_obs, train_window=train_window, oos_window=oos_window, step=step)

    # 多空组合收益序列
    positions = PositionBuilder(
        long_threshold=long_threshold,
        short_threshold=short_threshold,
    ).build(fv)
    port_returns = np.nansum(positions * fr, axis=1)

    sharpes = [_window_sharpe(port_returns, w) for w in windows]
    oos_sharpe = float(np.mean(sharpes)) if sharpes else 0.0

    ic_series = rank_ic_series(fv, fr)
    window_ic: List[float] = []
    for w in windows:
        seg = ic_series[w.oos_start:w.oos_end]
        seg = seg[np.isfinite(seg)]
        if seg.size:
            window_ic.append(float(np.mean(seg)))
    oos_ic: Optional[float] = float(np.mean(window_ic)) if window_ic else None

    return OOSMetrics(
        fid=str(fid),
        oos_sharpe=oos_sharpe,
        oos_ic=oos_ic,
        n_windows=len(windows),
        window_start=str(window_start),
        window_end=str(window_end),
        panel_fingerprint=str(panel_fingerprint),
    )


def evaluate_factor_oos(
    *,
    fid: str,
    expression: str,
    panel: "Panel",
    panel_fingerprint: Optional[str] = None,
    horizon: int = 1,
    evaluator: Optional[FactorEvaluator] = None,
    **window_kwargs: Any,
) -> OOSMetrics:
    """包装层：从面板求值 expression + 构造前瞻收益 → OOS 指标。

    ``evaluator`` 可注入（测试传进程内 FactorEvaluator；生产如需隔离可传
    注入 executor 的实例）。expression 已通过 codegen 的 AST 白名单校验
    （PROMOTED 因子），本旁路只读不算 trial，进程内求值风险可控。
    """
    close = panel.get_tri("close")
    if not is_some(close):
        raise OOSMetricsError("面板 close 字段缺失或全空壳，无法构造前瞻收益")

    ev = evaluator or FactorEvaluator(panel)
    try:
        factor_values = ev.evaluate(expression)
    except Exception as exc:  # noqa: BLE001 - 单个因子失败由上层治理循环跳过
        raise OOSMetricsError(f"因子表达式求值失败: {exc}") from exc

    fwd = forward_returns_from_close(close.value, horizon=horizon)
    shape = panel.shape()
    t_n = shape[0]
    fp = panel_fingerprint or getattr(panel, "artifact_id", "") or ""
    if not fp:
        raise OOSMetricsError("面板无产物身份（artifact_id），观察不可追溯")

    return oos_metrics_from_arrays(
        fid=fid,
        factor_values=factor_values,
        fwd_returns=fwd,
        panel_fingerprint=fp,
        window_start=panel.dates[0] if panel.dates else "0",
        window_end=panel.dates[min(t_n - 1, len(panel.dates) - 1)]
        if panel.dates else str(max(0, t_n - 1)),
        **window_kwargs,
    )

"""
滚动 OOS + walk-forward 切分。
"""
from dataclasses import dataclass
from typing import List
import numpy as np


@dataclass
class OOSWindow:
    """单个 OOS 窗口。"""
    train_start: int
    train_end: int
    oos_start: int
    oos_end: int

    def to_dict(self):
        return {
            "train_start": self.train_start, "train_end": self.train_end,
            "oos_start": self.oos_start, "oos_end": self.oos_end,
        }


def walk_forward_split(n_obs: int,
                       train_window: int = 500,
                       oos_window: int = 252,
                       step: int = 63) -> List[OOSWindow]:
    """Walk-forward 切分。"""
    windows = []
    start = 0
    while start + train_window + oos_window <= n_obs:
        windows.append(OOSWindow(
            train_start=start,
            train_end=start + train_window,
            oos_start=start + train_window,
            oos_end=start + train_window + oos_window,
        ))
        start += step
    if not windows:
        windows.append(OOSWindow(
            train_start=0,
            train_end=max(1, n_obs - oos_window),
            oos_start=max(1, n_obs - oos_window),
            oos_end=n_obs,
        ))
    return windows


def rolling_oos_sharpes(returns: np.ndarray,
                        windows: List[OOSWindow]) -> List[float]:
    """对给定收益序列，在每个 OOS 窗口内计算 Sharpe。"""
    sharpes = []
    for w in windows:
        seg = returns[w.oos_start:w.oos_end]
        if len(seg) < 2:
            sharpes.append(0.0)
            continue
        mu = float(np.mean(seg))
        sigma = float(np.std(seg))
        if sigma < 1e-9:
            sharpes.append(0.0)
        else:
            sharpes.append(mu / sigma * np.sqrt(252))
    return sharpes
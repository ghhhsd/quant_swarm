"""
加权规则（v3.1 修正③ + v3.6 新增 ICIR）。

关键设计：
1. equal：等权。
2. ic_weighted：用 OOS 窗口前的滚动 IC 绝对值作为权重。
3. risk_parity：按波动倒数加权。
4. icir_weighted（v3.6 新增）：IC 均值 / IC 标准差，惩罚 IC 波动大的因子。
5. 所有规则返回 (N,) 权重，和为 1。
6. IC 加权必须用 OOS 窗口前的数据（无未来信息）。
"""
from typing import List
import numpy as np


class WeightingSchemeImpl:
    """加权规则实现。"""

    @staticmethod
    def equal(n_factors: int) -> np.ndarray:
        """等权。"""
        if n_factors <= 0:
            return np.array([])
        return np.ones(n_factors) / n_factors

    @staticmethod
    def ic_weighted(factor_returns: List[np.ndarray],
                    oos_start: int,
                    ic_window: int) -> np.ndarray:
        """
        IC 加权。

        用 OOS 窗口前的 IC（训练段）作为权重。
        """
        n = len(factor_returns)
        if n == 0:
            return np.array([])
        if n == 1:
            return np.array([1.0])

        train_end = max(0, oos_start)
        train_start = max(0, train_end - ic_window)

        if train_end - train_start < 2:
            return np.ones(n) / n

        ics = []
        for fr in factor_returns:
            seg = fr[train_start:train_end]
            if len(seg) < 2 or np.std(seg) < 1e-9:
                ics.append(0.0)
            else:
                ics.append(abs(float(np.mean(seg))))

        ics = np.array(ics)
        if ics.sum() < 1e-9:
            return np.ones(n) / n
        return ics / ics.sum()

    @staticmethod
    def icir_weighted(factor_returns: List[np.ndarray],
                      oos_start: int,
                      ic_window: int) -> np.ndarray:
        """
        ICIR 加权（v3.6 新增）。

        ICIR = mean(IC) / std(IC)
        比单纯 IC 加权更稳健——惩罚"IC 波动大的因子"，
        而不只是"IC 均值低的因子"。

        对每个因子：
        1. 计算滚动 IC 序列（OOS 窗口前）
        2. ICIR = mean(IC) / std(IC)
        3. 权重 = |ICIR| / sum(|ICIR|)
        """
        n = len(factor_returns)
        if n == 0:
            return np.array([])
        if n == 1:
            return np.array([1.0])

        train_end = max(0, oos_start)
        train_start = max(0, train_end - ic_window)

        if train_end - train_start < 5:
            # 训练段太短，退化为等权
            return np.ones(n) / n

        icirs = []
        for fr in factor_returns:
            seg = fr[train_start:train_end]
            if len(seg) < 5:
                icirs.append(0.0)
                continue
            # 滚动 IC：用滚动窗口计算每个时点的"IC"
            # 简化：用滚动均值作为 IC 的代理
            rolling_ics = []
            sub_window = max(2, len(seg) // 5)
            for i in range(sub_window, len(seg)):
                sub = seg[i - sub_window:i]
                if np.std(sub) < 1e-9:
                    continue
                # 简化：用 sub 的均值 / std 作为"IC"
                ic_proxy = float(np.mean(sub)) / (float(np.std(sub)) + 1e-9)
                rolling_ics.append(ic_proxy)
            if not rolling_ics:
                icirs.append(0.0)
                continue
            mean_ic = float(np.mean(rolling_ics))
            std_ic = float(np.std(rolling_ics))
            if std_ic < 1e-9:
                icirs.append(0.0)
            else:
                icirs.append(mean_ic / std_ic)

        icirs = np.array(icirs)
        abs_icirs = np.abs(icirs)
        if abs_icirs.sum() < 1e-9:
            return np.ones(n) / n
        return abs_icirs / abs_icirs.sum()

    @staticmethod
    def risk_parity(factor_returns: List[np.ndarray],
                    oos_start: int,
                    ic_window: int) -> np.ndarray:
        """
        风险平价：按波动倒数加权。

        用 OOS 窗口前的波动（训练段），避免前视偏差。
        """
        n = len(factor_returns)
        if n == 0:
            return np.array([])
        if n == 1:
            return np.array([1.0])

        train_end = max(0, oos_start)
        train_start = max(0, train_end - ic_window)

        vols = []
        for fr in factor_returns:
            seg = fr[train_start:train_end] if train_end > train_start else fr
            if len(seg) < 2:
                vols.append(1.0)
            else:
                vols.append(np.std(seg) + 1e-9)

        vols = np.array(vols)
        inv_vols = 1.0 / vols
        return inv_vols / inv_vols.sum()


def compute_weights(scheme: str,
                    factor_returns: List[np.ndarray],
                    oos_start: int,
                    ic_window: int) -> np.ndarray:
    """统一入口：按规则计算权重。"""
    n = len(factor_returns)
    if scheme == "equal":
        return WeightingSchemeImpl.equal(n)
    elif scheme == "ic_weighted":
        return WeightingSchemeImpl.ic_weighted(
            factor_returns, oos_start, ic_window)
    elif scheme == "icir_weighted":
        return WeightingSchemeImpl.icir_weighted(
            factor_returns, oos_start, ic_window)
    elif scheme == "risk_parity":
        return WeightingSchemeImpl.risk_parity(
            factor_returns, oos_start, ic_window)
    else:
        raise ValueError(f"未知加权规则: {scheme}")
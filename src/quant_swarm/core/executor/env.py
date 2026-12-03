"""
受限执行环境（第 1 层：空 builtins + 白名单）。

关键设计：
1. 空 builtins：禁用 __import__、eval、exec、open 等。
2. 白名单函数：与 DSL 函数签名一致。
3. 白名单字段：来自数据契约。
4. 这只是"环境最小化"，不是"安全边界"——真正兜底靠子进程/Docker。
5. 提供"环境指纹"用于审计。
"""
from typing import Dict, Set, Any, Optional
import numpy as np

from quant_swarm.core.data import DEFAULT_DATA_CONTRACT
from quant_swarm.core.dsl.functions import FUNCTION_SIGNATURES


class RestrictedEnv:
    """
    受限执行环境。
    """

    def __init__(self, panel: Dict[str, np.ndarray],
                 contract=None,
                 features: Optional[Dict[str, np.ndarray]] = None):
        """
        panel：{字段名: 面板数据 (T, A)}
        contract：数据契约
        features：{特征名: 特征面板 (T, A)}（v5.6 FeatureBuilder 接入 L1）
                  由 FeatureResolver 产出，与 panel 字段一起注入 eval globals。
        """
        self.panel = panel
        self.contract = contract or DEFAULT_DATA_CONTRACT
        self.features = features or {}
        self.allowed_funcs = self._build_allowed_funcs()
        self.allowed_fields = set(panel.keys()) | set(self.features.keys())

    def _build_allowed_funcs(self) -> Dict[str, Any]:
        """构建白名单函数（与 DSL 签名一致）。"""
        return {
            "ts_mean": lambda x, w: _ts_rolling(x, w, np.mean),
            "ts_std": lambda x, w: _ts_rolling(x, w, np.std),
            "ts_sum": lambda x, w: _ts_rolling(x, w, np.sum),
            "ts_max": lambda x, w: _ts_rolling(x, w, np.max),
            "ts_min": lambda x, w: _ts_rolling(x, w, np.min),
            "ts_rank": lambda x, w: _ts_rolling(x, w, _rank_last),
            "abs": np.abs,
            "log": lambda x: np.log(np.abs(x) + 1e-9),
            "sqrt": lambda x: np.sqrt(np.abs(x)),
            "sign": np.sign,
            "clip": lambda x, lo, hi: np.clip(x, lo, hi),
            "rank": _cross_rank,
            "zscore": _cross_zscore,
        }

    def build_globals(self) -> Dict[str, Any]:
        """
        构建 eval 的 globals。

        - 空 builtins。
        - 白名单函数 + 字段 + 特征（v5.6）。
        """
        g = {"__builtins__": {}}
        g.update(self.allowed_funcs)
        g.update(self.panel)
        g.update(self.features)
        return g

    def fingerprint(self) -> Dict[str, Any]:
        """环境指纹：记录哪些函数/字段/特征被允许。"""
        return {
            "allowed_funcs": sorted(self.allowed_funcs.keys()),
            "allowed_fields": sorted(self.allowed_fields),
            "feature_names": sorted(self.features.keys()),
            "has_builtins": False,
            "contract_hash": self.contract.content_hash(),
        }


# =============================================================================
# 辅助函数（与回测引擎一致）
# =============================================================================

def _ts_rolling(x, w, fn):
    """与 factor_eval._ts_rolling 保持一致：窗口截至当日，沿窗口维归约。"""
    x = np.asarray(x, dtype=float)
    w = int(w)
    if w <= 0 or w > len(x):
        return np.full(x.shape, np.nan, dtype=float)
    windows = np.lib.stride_tricks.sliding_window_view(x, w, axis=0)
    out = np.full(x.shape, np.nan, dtype=float)
    if fn is _rank_last:
        out[w - 1:] = fn(windows)
    else:
        out[w - 1:] = fn(windows, axis=2)
    return out


def _rank_last(a, axis=None):
    """滚动窗口内最后一个元素的截面排名，(T-w+1, A, w) -> (T-w+1, A)。"""
    last = np.take(a, -1, axis=-1)
    return (a < last[..., None]).sum(axis=-1) / a.shape[-1]


def _cross_rank(x):
    return np.apply_along_axis(
        lambda row: (row.argsort().argsort() + 1) / len(row), 1, x)


def _cross_zscore(x):
    m = np.nanmean(x, axis=1, keepdims=True)
    s = np.nanstd(x, axis=1, keepdims=True)
    return (x - m) / (s + 1e-9)
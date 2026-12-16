"""
因子值计算（向量化）。

关键设计：
1. 在面板上求值表达式，返回 (T, A) 因子值矩阵。
2. 函数实现与 DSL 签名一致。
3. 时间序列函数用 sliding_window_view 向量化。
"""
from contextlib import contextmanager
from typing import Dict, Any
import warnings

import numpy as np

from qkernel.backtest.panel import PanelData


# 全 NaN 截面行（停牌 / 无数据日）上 nanmean/nanstd 发出的两条已知无害
# RuntimeWarning。这些行下游由 isfinite 过滤，数值语义不变；只静默这两条
# 精确消息，不全局静默其它警告（负向对照见 test_evaluator_warning_suppression）。
_EMPTY_SLICE_WARNINGS = (
    "Mean of empty slice",
    "Degrees of freedom <= 0 for slice",
)


@contextmanager
def suppress_empty_slice_warnings():
    """抑制全 NaN 截面行上 nanmean/nanstd 的已知无害 RuntimeWarning。

    - 只 filter 上面两条精确消息（message 前缀匹配），不动其它警告；
    - 不改数值：全 NaN 行仍返回 NaN，有效行 zscore 与抑制前逐元素一致；
    - 作用域仅限 with 块，退出后 warnings 过滤器自动还原。
    """
    with warnings.catch_warnings():
        for message in _EMPTY_SLICE_WARNINGS:
            warnings.filterwarnings(
                "ignore", message=message, category=RuntimeWarning)
        yield


class FactorEvaluator:
    """因子值计算器。

    v6.14：可注入 executor（DockerExecutor/SubprocessExecutor），使因子代码在
    容器隔离内求值而非主进程 eval。executor 为 None 时回退进程内 eval（保留
    现有测试/降级路径）；注入时走受限执行，且「必须上 Docker 隔离」的生产
    路径应注入 DockerExecutor。
    """

    def __init__(self, panel: PanelData, executor=None):
        self.panel = panel
        self._executor = executor
        self._funcs = self._build_funcs()

    def _build_funcs(self) -> Dict[str, Any]:
        return {
            "ts_mean": lambda x, w: _ts_rolling(x, int(w), np.mean),
            "ts_std": lambda x, w: _ts_rolling(x, int(w), np.std),
            "ts_sum": lambda x, w: _ts_rolling(x, int(w), np.sum),
            "ts_max": lambda x, w: _ts_rolling(x, int(w), np.max),
            "ts_min": lambda x, w: _ts_rolling(x, int(w), np.min),
            "ts_rank": lambda x, w: _ts_rolling(x, int(w), _rank_last),
            "abs": np.abs,
            "log": lambda x: np.log(np.abs(x) + 1e-9),
            "sqrt": lambda x: np.sqrt(np.abs(x)),
            "sign": np.sign,
            "clip": lambda x, lo, hi: np.clip(x, lo, hi),
            "rank": _cross_rank,
            "zscore": _cross_zscore,
        }

    def _resolve_features(self, code: str) -> dict:
        """解析表达式引用的扩展特征（如 skewness_60/kurtosis_20）。

        DSL 白名单（EXTENDED_ALLOWED_FIELDS）允许特征名像字段一样被引用，
        AST 检查因此放行；沙箱/进程内求值必须同步把这些特征面板注入 globals，
        否则会出现「AST 通过但求值 NameError」的口径裂缝（真机实测）。
        无 panel_data 或解析失败时返回空字典，行为与旧版一致。
        """
        try:
            from qkernel.features.resolver import FeatureResolver
            resolved = FeatureResolver(self.panel).resolve_expr(code)
            return resolved.features or {}
        except Exception:
            return {}

    def evaluate(self, code: str) -> np.ndarray:
        """求值表达式，返回 (T, A) 因子值矩阵。

        若注入 executor（Docker/子进程），则走隔离求值；否则进程内 eval。
        """
        features = self._resolve_features(code)
        if self._executor is not None:
            return self._evaluate_isolated(code, features)

        env = {"__builtins__": {}}
        env.update(self._funcs)
        env.update(self.panel.fields)
        env.update(features)
        try:
            result = eval(code, env, {})
        except Exception as e:
            raise ValueError(f"表达式求值失败: {e}")
        return np.asarray(result, dtype=float)

    def _evaluate_isolated(self, code: str, features: dict = None) -> np.ndarray:
        """通过 executor 在隔离环境求值，返回因子值矩阵。"""
        from qkernel.executor import RestrictedEnv
        env = RestrictedEnv(self.panel.fields, features=features or {})
        result = self._executor.execute(code, env.build_globals())
        if not result.ok:
            raise ValueError(f"隔离求值失败: {result.reason}")
        if result.return_value is None:
            raise ValueError("隔离求值未返回因子值")
        return np.asarray(result.return_value, dtype=float)

    def evaluate_batch(self, codes: list) -> np.ndarray:
        """批量求值，返回 (N, T, A) 因子值张量。

        v6.18：若注入的 executor 支持 execute_batch（Docker/子进程），则一次
        隔离环境求值多个表达式（复用容器/进程，消除逐因子的冷启动开销）；
        否则逐表达式求值。
        """
        if self._executor is not None and hasattr(self._executor,
                                                  "execute_batch"):
            return self._evaluate_batch_isolated(codes)
        results = [self.evaluate(code) for code in codes]
        return np.stack(results, axis=0)

    def _evaluate_batch_isolated(self, codes: list) -> np.ndarray:
        """通过 executor 的 execute_batch 一次隔离环境求值多个表达式。"""
        from qkernel.executor import RestrictedEnv
        env = RestrictedEnv(self.panel.fields)
        result = self._executor.execute_batch(codes, env.build_globals())
        if not result.ok:
            raise ValueError(f"隔离批量求值失败: {result.reason}")
        values = result.return_value
        if not isinstance(values, list) or len(values) != len(codes):
            raise ValueError("隔离批量求值返回数量与表达式数不匹配")
        arrays = []
        for i, v in enumerate(values):
            if v is None:
                raise ValueError(f"隔离批量求值第 {i} 个表达式失败: {codes[i]}")
            arrays.append(np.asarray(v, dtype=float))
        return np.stack(arrays, axis=0)


# =============================================================================
# 辅助函数（向量化实现）
# =============================================================================

def _ts_rolling(x: np.ndarray, w: int, fn) -> np.ndarray:
    """
    时间序列滚动窗口（向量化）。

    windows 形状为 (T-w+1, A, w)，归约必须沿窗口维 axis=2，
    输出 (T-w+1, A) 后从下标 w-1 写回，表示"截至当日"的窗口。
    """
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


def _rank_last(a: np.ndarray, axis=None) -> np.ndarray:
    """滚动窗口内最后一个元素的截面排名，(T-w+1, A, w) -> (T-w+1, A)。"""
    last = np.take(a, -1, axis=-1)
    return (a < last[..., None]).sum(axis=-1) / a.shape[-1]


def _cross_rank(x: np.ndarray) -> np.ndarray:
    """截面排名。"""
    return np.apply_along_axis(
        lambda row: (row.argsort().argsort() + 1) / len(row), 1, x
    )


def _cross_zscore(x: np.ndarray) -> np.ndarray:
    """截面 zscore。全 NaN 截面行（停牌）的 nan 聚合警告由 evaluator 层抑制。"""
    with suppress_empty_slice_warnings():
        m = np.nanmean(x, axis=1, keepdims=True)
        s = np.nanstd(x, axis=1, keepdims=True)
        return (x - m) / (s + 1e-9)
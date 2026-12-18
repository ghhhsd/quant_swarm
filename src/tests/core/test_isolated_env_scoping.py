"""Q127 隔离求值环境按引用字段裁剪。

真实 fused_all 957×5573 面板全字段 JSON payload 1.09GB，单因子隔离求值
父进程序列化 20s + 子进程 40s，超过 30s 超时直接失败；按表达式引用字段
裁剪后单字段 110MB（约 1/10），数值与全量注入逐位一致。
"""
import numpy as np
import pytest

from qdata import generate_synthetic_data, PanelBuilder
from qkernel.backtest import FactorEvaluator
from qkernel.executor import ExecutorResult, SubprocessExecutor


def _panel(n_days=120, n_assets=12):
    return PanelBuilder().build(generate_synthetic_data(n_days, n_assets, seed=7))


class _RecordingExecutor:
    """记录每次隔离求值拿到的 env_globals，不真正执行。"""
    mode = "recording"

    def __init__(self, shape):
        self.calls = []
        self._shape = shape

    def execute(self, code, env_globals=None):
        self.calls.append((code, dict(env_globals or {})))
        return ExecutorResult(
            ok=True, mode=self.mode,
            return_value=np.zeros(self._shape, dtype=float))


def test_isolated_env_injects_referenced_fields_only():
    panel = _panel()
    rec = _RecordingExecutor(panel.shape())
    ev = FactorEvaluator(panel, executor=rec)
    ev.evaluate("ts_mean(returns, 20) - ts_mean(returns, 60)")

    env = rec.calls[0][1]
    data_fields = set(panel.fields)
    assert {k for k in env if k in data_fields} == {"returns"}
    for name in data_fields - {"returns"}:
        assert name not in env


def test_isolated_env_injects_all_referenced_fields():
    panel = _panel()
    rec = _RecordingExecutor(panel.shape())
    ev = FactorEvaluator(panel, executor=rec)
    ev.evaluate("close / market_cap + zscore(turnover)")

    env = rec.calls[0][1]
    data_fields = set(panel.fields)
    assert {k for k in env if k in data_fields} == {
        "close", "market_cap", "turnover"}
    assert "ts_mean" in env  # 白名单函数始终注入


def test_isolated_env_invalid_syntax_falls_back_to_all_fields():
    """语法非法时回退全量字段，保持旧错误路径（不吞错、不静默裁剪）。"""
    panel = _panel()
    rec = _RecordingExecutor(panel.shape())
    ev = FactorEvaluator(panel, executor=rec)
    ev.evaluate("ts_mean(returns, 5")

    env = rec.calls[0][1]
    assert set(panel.fields) <= set(env)


def test_isolated_env_matches_in_process_values():
    panel = _panel()
    expr = "ts_mean(returns, 5) * (volume / close)"
    inproc = FactorEvaluator(panel).evaluate(expr)
    iso = FactorEvaluator(
        panel, executor=SubprocessExecutor(timeout_s=30.0)).evaluate(expr)
    assert iso.shape == inproc.shape
    assert np.allclose(inproc, iso, equal_nan=True)


def test_isolated_env_unknown_field_still_fails():
    panel = _panel()
    ev = FactorEvaluator(panel, executor=SubprocessExecutor(timeout_s=30.0))
    with pytest.raises(ValueError, match="隔离求值失败"):
        ev.evaluate("ts_mean(not_a_field, 5)")


def test_isolated_env_extended_feature_still_resolved():
    panel = _panel(n_days=200, n_assets=12)
    ev = FactorEvaluator(panel, executor=SubprocessExecutor(timeout_s=30.0))
    fv = ev.evaluate("skewness_60")
    assert fv.shape == (200, 12)
    assert np.all(np.isfinite(fv[60:]))

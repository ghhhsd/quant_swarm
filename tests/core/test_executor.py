"""受限执行测试。"""
import numpy as np
import pytest

from core.executor import (
    RestrictedEnv, SubprocessExecutor, Executor, ExecutorMode,
    ExecutorResult, compute_metrics,
)
from core.executor.testset import (
    AST_ATTACK_CASES, SEMANTIC_DANGER_CASES,
    RESOURCE_ABUSE_CASES, LEGIT_CASES, all_test_cases,
)
from core.dsl import DSLChecker
from core.data import generate_synthetic_data
from main_tier.l1_favor.failure import FailureType


def _make_panel(n_days=100, n_assets=10):
    from core.data import DATA_CONTRACT
    from core.backtest import PanelBuilder
    df = generate_synthetic_data(n_days, n_assets, seed=42)
    return PanelBuilder().build(df)


def test_restricted_env_no_builtins():
    panel = _make_panel()
    env = RestrictedEnv(panel.fields)
    g = env.build_globals()
    assert g["__builtins__"] == {}
    assert "__import__" not in g


def test_restricted_env_allowed_funcs():
    panel = _make_panel()
    env = RestrictedEnv(panel.fields)
    g = env.build_globals()
    assert "ts_mean" in g
    assert "zscore" in g
    assert "returns" in g
    assert "eval" not in g
    assert "exec" not in g


def test_executor_mode_switch():
    sub = Executor(mode=ExecutorMode.SUBPROCESS)
    assert sub.mode == ExecutorMode.SUBPROCESS


def test_no_env_globals():
    executor = SubprocessExecutor()
    result = executor.execute("ts_mean(returns, 20)", None)
    assert not result.ok
    assert result.failure_type == FailureType.BACKTEST


def test_docker_executor_stub():
    executor = Executor(mode=ExecutorMode.DOCKER, timeout_s=10.0)
    panel = _make_panel()
    env = RestrictedEnv(panel.fields)
    with pytest.raises(NotImplementedError):
        executor.execute("ts_mean(returns, 20)", env.build_globals())


def test_security_metrics():
    dsl_checker = DSLChecker()
    panel = _make_panel()
    env = RestrictedEnv(panel.fields)
    executor = SubprocessExecutor(timeout_s=5.0)
    metrics = compute_metrics(dsl_checker, executor)
    assert metrics.escape_test_pass_rate > 0.5


def test_no_absolute_claim():
    import core.executor.executor as ex
    import core.executor.env as env_mod
    for mod in (ex, env_mod):
        doc = mod.__doc__ or ""
        assert "100%" not in doc


def test_testset_cases():
    cases = all_test_cases()
    assert len(cases) > 0
    stages = {c.expected_stage for c in cases}
    assert "ast" in stages
    assert "ok" in stages
"""L4 沙箱测试。"""
import pytest

from main_tier.l4_sandbox import SandboxLayer
from main_tier.l4_sandbox.sandbox import _pit_check
from core.executor import ExecutorMode


def test_sandbox_check_valid():
    sandbox = SandboxLayer()
    result = sandbox.check("ts_mean(returns, 20)")
    assert result.ok
    assert result.stage == "ok"
    assert result.inferred_type == "float64"


def test_sandbox_check_ast_failure():
    sandbox = SandboxLayer()
    result = sandbox.check("__import__('os')")
    assert not result.ok
    assert result.stage == "ast"


def test_sandbox_check_semantic_failure():
    sandbox = SandboxLayer()
    deep = "ts_mean(" * 20 + "returns" + ", 5)" * 20
    result = sandbox.check(deep)
    assert not result.ok
    assert result.stage in ("semantic", "ast")


def test_sandbox_check_contract_failure():
    sandbox = SandboxLayer()
    result = sandbox.check("ts_mean(returns, returns)")
    assert not result.ok
    assert result.stage == "contract"


def test_sandbox_execute_dsl_fail():
    sandbox = SandboxLayer()
    panel = {"returns": None}  # 空 panel，DSL 层先失败
    result = sandbox.execute("__import__('os')", panel)
    assert not result.ok


def test_sandbox_pit_future_field_rejected():
    reasons = _pit_check("ts_mean(forward_returns, 20)", {"forward_returns"})
    assert reasons
    assert any("未来字段" in r for r in reasons)
    assert _pit_check("ts_mean(returns, 20)", {"returns"}) == []


def test_sandbox_docker_mode_no_daemon():
    """Docker 模式已实现；daemon 未运行时显式失败（不静默降级）。"""
    sandbox = SandboxLayer(executor_mode=ExecutorMode.DOCKER)
    result = sandbox.execute("ts_mean(returns, 20)", {"returns": None})
    assert not result.ok


def test_sandbox_subprocess_returns_values():
    """subprocess 模式正确返回因子值（不再是丢弃结果的桩）。"""
    import numpy as np
    sandbox = SandboxLayer()  # 默认 subprocess
    panel = {"returns": np.array([[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]])}
    result = sandbox.execute("ts_mean(returns, 3)", panel)
    assert result.ok
    assert result.return_value is not None
    assert np.asarray(result.return_value).shape == (3, 2)
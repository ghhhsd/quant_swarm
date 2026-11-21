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


def test_sandbox_docker_stub():
    sandbox = SandboxLayer(executor_mode=ExecutorMode.DOCKER)
    result = sandbox.execute("ts_mean(returns, 20)", {"returns": None})
    # Docker 模式是桩，但 DSL 通过后才到 executor
    assert not result.ok
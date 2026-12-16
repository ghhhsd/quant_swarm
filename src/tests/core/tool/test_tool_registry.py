"""Tool 注册表 + 执行器测试。

覆盖：
1. 注册成功
2. 重复注册被拒
3. 执行成功
4. 执行失败（异常）
5. 参数校验
6. 未注册 Tool 执行被拒
"""
import pytest

from qagents.tool.registry import ToolRegistry
from qagents.tool.executor import ToolExecutor
from qagents.tool.contract import ToolContract, ToolPermission, ToolResult
from qledger.event_log import SqliteEventLog


def _make_registry(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    return ToolRegistry(log), log


def _make_tool(name="test_tool", handler=None):
    return ToolContract(
        name=name,
        description="test tool",
        input_schema={"required": ["x"]},
        output_schema={"type": "number"},
        permission=ToolPermission.EXECUTE,
        handler=handler or (lambda x: x * 2),
    )


def test_register_success(tmp_path):
    """注册成功。"""
    registry, _ = _make_registry(tmp_path)
    reg = registry.register(_make_tool())
    assert reg.name == "test_tool"
    assert registry.exists("test_tool")


def test_register_duplicate_rejected(tmp_path):
    """重复注册被拒。"""
    registry, _ = _make_registry(tmp_path)
    registry.register(_make_tool())
    with pytest.raises(ValueError):
        registry.register(_make_tool())


def test_execute_success(tmp_event_log, tmp_path):
    """执行成功。"""
    registry, _ = _make_registry(tmp_path)
    registry.register(_make_tool())
    executor = ToolExecutor(registry, event_log=tmp_event_log)
    result = executor.execute("test_tool", {"x": 5})
    assert result.ok
    assert result.output == 10


def test_execute_missing_param(tmp_event_log, tmp_path):
    """缺少参数被拒。"""
    registry, _ = _make_registry(tmp_path)
    registry.register(_make_tool())
    executor = ToolExecutor(registry, event_log=tmp_event_log)
    result = executor.execute("test_tool", {})
    assert not result.ok
    assert "缺少参数" in result.error


def test_execute_unregistered(tmp_event_log, tmp_path):
    """未注册 Tool 执行被拒。"""
    registry, _ = _make_registry(tmp_path)
    executor = ToolExecutor(registry, event_log=tmp_event_log)
    result = executor.execute("nonexistent", {"x": 1})
    assert not result.ok
    assert "未注册" in result.error


def test_execute_handler_exception(tmp_event_log, tmp_path):
    """handler 抛异常时返回错误。"""
    registry, _ = _make_registry(tmp_path)
    def bad_handler(x):
        raise ValueError("bad")
    registry.register(_make_tool(handler=bad_handler))
    executor = ToolExecutor(registry, event_log=tmp_event_log)
    result = executor.execute("test_tool", {"x": 1})
    assert not result.ok
    assert "ValueError" in result.error


def test_list_all(tmp_path):
    """列出所有 Tool。"""
    registry, _ = _make_registry(tmp_path)
    registry.register(_make_tool("tool_a"))
    registry.register(_make_tool("tool_b"))
    assert set(registry.list_all()) == {"tool_a", "tool_b"}
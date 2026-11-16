"""Tool 层（MCP 对齐，v5.1）。"""
from core.tool.contract import (
    ToolContract, ToolPermission, ToolResult, ToolFailure,
)
from core.tool.registry import ToolRegistry
from core.tool.executor import ToolExecutor

__all__ = [
    "ToolContract", "ToolPermission", "ToolResult", "ToolFailure",
    "ToolRegistry", "ToolExecutor",
]
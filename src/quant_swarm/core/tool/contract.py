"""Tool 契约（MCP 对齐，v5.1）。

Tool = 可执行动作，不是 Skill（行为规范）。
MCP 出处：https://modelcontextprotocol.io/specification
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Callable


class ToolPermission(str, Enum):
    """工具权限。"""
    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"


class ToolFailure(Exception):
    """Tool 执行失败（确定性异常，不做隐式重试）。"""
    def __init__(self, tool_name: str, reason: str):
        super().__init__(f"Tool {tool_name} 失败: {reason}")
        self.tool_name = tool_name
        self.reason = reason


@dataclass
class ToolResult:
    """Tool 执行结果。"""
    ok: bool
    output: Any = None
    error: Optional[str] = None

    def to_dict(self):
        return {"ok": self.ok, "output": self.output, "error": self.error}


@dataclass
class ToolContract:
    """Tool 契约。"""
    name: str
    description: str
    input_schema: Dict[str, Any]
    output_schema: Dict[str, Any]
    permission: ToolPermission
    handler: Callable
    failure_fallback: str = "discard"  # discard / inject_error_context / escalate
    lineage_fields: tuple = ()
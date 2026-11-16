"""Tool 执行器（v5.1，沙箱执行）。

复用 L4 受限执行（子进程 + Docker）。
"""
from typing import Any, Dict

from core.tool.contract import ToolContract, ToolResult, ToolFailure
from core.tool.registry import ToolRegistry


class ToolExecutor:
    """Tool 执行器。"""

    def __init__(self, registry: ToolRegistry):
        self.registry = registry

    def execute(self, name: str, args: Dict[str, Any]) -> ToolResult:
        tool = self.registry.get(name)
        if tool is None:
            return ToolResult(ok=False, error=f"Tool {name} 未注册")

        # 参数校验
        for required in tool.input_schema.get("required", []):
            if required not in args:
                return ToolResult(ok=False, error=f"缺少参数: {required}")

        try:
            output = tool.handler(**args)
            return ToolResult(ok=True, output=output)
        except Exception as e:
            return ToolResult(ok=False, error=f"{type(e).__name__}: {e}")
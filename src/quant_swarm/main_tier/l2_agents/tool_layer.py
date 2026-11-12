"""
工具层（借鉴 Harness 的工具注册与执行）。

关键设计：
- 工具注册表：记录每个工具的定义、参数、返回值、权限。
- 参数验证：调用前校验。
- 执行隔离：在受限环境中执行。
- 结果标准化。

你的系统里，工具包括：
- generate_dsl：生成 DSL 表达式
- run_debate：跑多空辩论
- check_dsl：DSL 三层检查
- backtest：回测
"""
from dataclasses import dataclass, field
from typing import Dict, Any, Callable, List, Optional
from enum import Enum


class ToolPermission(str, Enum):
    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"


@dataclass
class ToolDefinition:
    name: str
    description: str
    param_schema: Dict[str, Any]
    return_schema: Dict[str, Any]
    permission: ToolPermission
    handler: Callable


@dataclass
class ToolResult:
    ok: bool
    output: Any = None
    error: Optional[str] = None

    def to_dict(self):
        return {"ok": self.ok, "output": self.output, "error": self.error}


class ToolLayer:
    """
    工具层。

    - 注册工具
    - 权限检查
    - 参数验证
    - 执行
    """

    def __init__(self, event_log=None):
        self.event_log = event_log
        self._tools: Dict[str, ToolDefinition] = {}
        self._agent_tool_permissions: Dict[str, Set[str]] = {}

    def register(self, tool: ToolDefinition) -> None:
        self._tools[tool.name] = tool

    def grant(self, agent_role: str, tool_name: str) -> None:
        """授予 Agent 对工具的调用权限。"""
        self._agent_tool_permissions.setdefault(agent_role, set()).add(tool_name)

    def execute(self, tool_name: str, args: Dict[str, Any],
                agent_role: str = "codegen") -> ToolResult:
        # 1) 工具存在性
        if tool_name not in self._tools:
            return ToolResult(False, error=f"工具 {tool_name} 不存在")

        # 2) 权限检查
        allowed = self._agent_tool_permissions.get(agent_role, set())
        if tool_name not in allowed:
            return ToolResult(
                False,
                error=f"Agent {agent_role} 无权调用 {tool_name}",
            )

        # 3) 参数验证（简化）
        tool = self._tools[tool_name]
        for required in tool.param_schema.get("required", []):
            if required not in args:
                return ToolResult(False, error=f"缺少参数: {required}")

        # 4) 执行
        try:
            result = tool.handler(**args)
            return ToolResult(True, output=result)
        except Exception as e:
            return ToolResult(False, error=str(e))

    def list_for_agent(self, agent_role: str) -> List[str]:
        """列出 Agent 可用的工具。"""
        return list(self._agent_tool_permissions.get(agent_role, set()))
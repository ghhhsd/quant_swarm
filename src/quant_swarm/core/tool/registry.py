"""Tool 注册表（MCP 对齐，v5.1）。"""
from dataclasses import dataclass
from typing import Dict, List, Optional

from core.tool.contract import ToolContract
from core.event_log import EventLog, GLOBAL_EVENT_LOG


@dataclass
class ToolRegistration:
    name: str
    permission: str
    event_hash: str


class ToolRegistry:
    """Tool 注册表。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._tools: Dict[str, ToolContract] = {}

    def register(self, tool: ToolContract) -> ToolRegistration:
        if tool.name in self._tools:
            raise ValueError(f"Tool {tool.name} 已注册")
        self._tools[tool.name] = tool
        ev = self.event_log.append("tool_registered", {
            "name": tool.name,
            "permission": tool.permission.value,
            "failure_fallback": tool.failure_fallback,
        })
        return ToolRegistration(
            name=tool.name,
            permission=tool.permission.value,
            event_hash=ev.content_hash,
        )

    def get(self, name: str) -> Optional[ToolContract]:
        return self._tools.get(name)

    def exists(self, name: str) -> bool:
        return name in self._tools

    def list_all(self) -> List[str]:
        return list(self._tools.keys())
"""Tool 注册表（MCP 对齐，v5.1）。"""
from dataclasses import dataclass
from typing import Dict, List, Optional

from quant_swarm.core.tool.contract import ToolContract
from quant_swarm.core.tool.fingerprint import tool_impl_hash
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core import events as flow_events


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

        # v6.1：MCP 外部 server 不得持有影响决策的隐状态——第二个事实源。
        if tool.is_mcp and tool.external_stateful:
            self.event_log.append(flow_events.MCP_HIDDEN_STATE_REJECTED, {
                "name": tool.name,
                "reason": "外部 server 持有隐状态，拒绝纳入事件流权威链",
            })
            raise ValueError(
                f"MCP 工具 {tool.name} 声明了外部隐状态，拒绝注册")

        self._tools[tool.name] = tool
        ev = self.event_log.append(flow_events.TOOL_REGISTERED, {
            "name": tool.name,
            "permission": tool.permission.value,
            "failure_fallback": tool.failure_fallback,
            # v6.1：注册期冻结行为血统，后续指纹对账以此为基线
            "version": int(tool.version),
            "purity": getattr(tool.purity, "value", str(tool.purity)),
            "replay_policy": getattr(
                tool.replay_policy, "value", str(tool.replay_policy)),
            "impl_hash": tool_impl_hash(tool),
            "dependency_versions": dict(tool.dependency_versions),
            "data_snapshot_version": str(tool.data_snapshot_version),
            "internal_trials": int(tool.internal_trials),
            "is_mcp": bool(tool.is_mcp),
            "external_stateful": bool(tool.external_stateful),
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
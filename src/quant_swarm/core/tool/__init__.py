"""Tool 层（MCP 对齐，v6.1：purity 二分 + 可重放语义）。"""
from quant_swarm.core.tool.contract import (
    ToolContract, ToolPermission, ToolPurity, ToolReplayPolicy,
    ToolResult, ToolFailure,
)
from quant_swarm.core.tool.fingerprint import (
    ToolFingerprint, compute_tool_fingerprint, derive_impl_hash,
    tool_impl_hash,
)
from quant_swarm.core.tool.pit_guard import PITGuard
from quant_swarm.core.tool.registry import ToolRegistry
from quant_swarm.core.tool.executor import ToolExecutor

__all__ = [
    "ToolContract", "ToolPermission", "ToolPurity", "ToolReplayPolicy",
    "ToolResult", "ToolFailure",
    "ToolFingerprint", "compute_tool_fingerprint",
    "derive_impl_hash", "tool_impl_hash",
    "PITGuard", "ToolRegistry", "ToolExecutor",
]
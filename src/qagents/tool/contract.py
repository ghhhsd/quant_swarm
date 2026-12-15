"""Tool 契约（MCP 对齐，v6.1：purity 二分 + 可重放语义）。

Tool = 可执行动作，不是 Skill（行为规范）。
MCP 出处：https://modelcontextprotocol.io/specification

v6.1 的关键修正：把 Tool 从"同质的一类可执行动作"拆成 pure / effectful
两类。两者重放语义相反：

- pure：重放 = 重算，可缓存、可复用；
- effectful：重放 = 重复副作用，必须选一种钉死的可重放语义。

默认按 effectful + unreplayable 处理（保守）。version 是人声明的，必要但
非充分：真正决定工具行为的是 impl_hash + 关键依赖版本 + 数据快照版本，
它们一起进 ToolFingerprint（见 core/tool/fingerprint.py）。
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Callable


class ToolPermission(str, Enum):
    """工具权限。"""
    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"


class ToolPurity(str, Enum):
    """工具纯度：可重算性判定的第一分叉。"""
    PURE = "pure"              # 无外部状态变化，重放 = 重算
    EFFECTFUL = "effectful"    # 有副作用，重放 = 重复执行副作用


class ToolReplayPolicy(str, Enum):
    """effectful 工具必须三选一的可重放语义。"""

    IDEMPOTENT_KEY = "idempotent_key"    # (a) 幂等键，重复执行外部安全
    EXECUTED_RECORD = "executed_record"  # (b) 命中已执行记录则跳过，读回结果
    UNREPLAYABLE = "unreplayable"        # (c) 禁止出现在任何重放路径


class ToolFailure(Exception):
    """Tool 执行失败（确定性异常，不做隐式重试）。"""
    def __init__(self, tool_name: str, reason: str):
        super().__init__(f"Tool {tool_name} 失败: {reason}")
        self.tool_name = tool_name
        self.reason = reason


@dataclass
class ToolResult:
    """Tool 执行结果（v6.1 增加指纹与失败归属，既有字段语义不变）。"""
    ok: bool
    output: Any = None
    error: Optional[str] = None
    fingerprint: str = ""
    failure_type: str = ""
    replay_skipped: bool = False
    trial_hids: tuple = ()

    def to_dict(self):
        return {
            "ok": self.ok, "output": self.output, "error": self.error,
            "fingerprint": self.fingerprint,
            "failure_type": self.failure_type,
            "replay_skipped": self.replay_skipped,
            "trial_hids": list(self.trial_hids),
        }


@dataclass
class ToolContract:
    """Tool 契约（冻结件；自动机制不得改写）。"""

    name: str
    description: str
    input_schema: Dict[str, Any]
    output_schema: Dict[str, Any]
    permission: ToolPermission
    handler: Callable
    failure_fallback: str = "discard"  # discard / inject_error_context / escalate
    lineage_fields: tuple = ()

    # v6.1：行为血统。version 是人声明的，impl_hash 等才是真实行为指纹。
    version: int = 1
    purity: ToolPurity = ToolPurity.EFFECTFUL
    replay_policy: ToolReplayPolicy = ToolReplayPolicy.UNREPLAYABLE
    impl_hash: str = ""                       # 空则最佳努力从 handler 推导
    dependency_versions: Dict[str, str] = field(default_factory=dict)
    data_snapshot_version: str = ""

    # 聚合/搜索类工具在注册期声明的内部有效试验数。执行期由系统据此派生
    # trial_counter 记录——工具返回值里的 counted_in_n 一律忽略。
    internal_trials: int = 0

    # MCP 边界：外部 server 不得持有影响决策的隐状态。
    is_mcp: bool = False
    external_stateful: bool = False

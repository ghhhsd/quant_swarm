"""Tool 执行器（v6.1：事件化 + 可重放语义 + 参数级 PIT + 系统派生 N）。

v5.1 版本只有 15 行：查参数 → 调 handler → 抓异常。工具调用在事件流里
完全隐形，重放时会重复执行副作用，聚合工具偷偷搜索也不计 N。v6.1 把
执行器改造成公理边界检查点：

1. 每次调用先写 `tool_invoked`（含工具指纹），成功写 `tool_completed`
   （含输出哈希与固化结果），失败写 `tool_infra_failure`；
2. pure 重放 = 重算；effectful 按 idempotent_key / executed_record /
   unreplayable 三选一，未声明者按 unreplayable 拒绝；
3. PIT / holdout 参数级断言是前置不变量，白名单全绿也不许越界；
4. 聚合工具的 internal_trials 由系统据此派生 trial_counter 记录，
   忽略工具返回值里的 counted_in_n；
5. MCP 调用的请求/响应都落事件流，外部隐状态注册期即拒绝。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

from quant_swarm.core import events as flow_events
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core.stats.trial_counter import ScreeningLevel, SearchBatchCounter
from quant_swarm.core.tool.contract import (
    ToolContract, ToolResult, ToolPurity, ToolReplayPolicy,
)
from quant_swarm.core.tool.fingerprint import (
    ToolFingerprint, canonical_json, compute_tool_fingerprint,
)
from quant_swarm.core.tool.pit_guard import PITGuard
from quant_swarm.core.tool.registry import ToolRegistry

TOOL_INFRA = "tool_infra"   # 与 FailureType.TOOL_INFRA 对应


def _json_safe(value: Any) -> Any:
    """事件 payload 必须可序列化；不可序列化对象退化为其 repr。"""
    try:
        json.dumps(value, ensure_ascii=False)
        return value
    except (TypeError, ValueError):
        return repr(value)


def _output_hash(output: Any) -> str:
    return hashlib.sha256(
        canonical_json(_json_safe(output)).encode()).hexdigest()


class ToolExecutor:
    """工具执行器（冻结治理下的唯一执行入口）。"""

    def __init__(self,
                 registry: ToolRegistry,
                 event_log: Optional[EventLog] = None,
                 trial_counter: Optional[SearchBatchCounter] = None,
                 pit_guard: Optional[PITGuard] = None):
        self.registry = registry
        self.event_log = event_log or registry.event_log or GLOBAL_EVENT_LOG
        self.trial_counter = trial_counter
        self.pit_guard = pit_guard or PITGuard()

    def execute(self, name: str, args: Dict[str, Any], *,
                trace_id: str = "",
                requester: str = "",
                replay: bool = False) -> ToolResult:
        """执行一次工具调用；replay=True 走可重放路径。"""
        tool = self.registry.get(name)
        if tool is None:
            return ToolResult(ok=False, error=f"Tool {name} 未注册")

        for required in tool.input_schema.get("required", []):
            if required not in args:
                return ToolResult(ok=False, error=f"缺少参数: {required}")

        fp = compute_tool_fingerprint(tool, args)

        # 前置不变量：参数级 PIT / holdout 断言（不可被白名单绕过）
        allowed, reason = self.pit_guard.check(name, args, requester)
        if not allowed:
            self.event_log.append(flow_events.TOOL_PIT_VIOLATION, {
                "tool": name, "fingerprint": fp.combined_hash,
                "reason": reason, "trace_id": trace_id,
                "decision": "deterministic_reject",
            })
            return ToolResult(
                ok=False, error=reason, fingerprint=fp.combined_hash)

        if replay:
            return self._replay(tool, args, fp, trace_id)
        return self._execute_fresh(tool, args, fp, trace_id)

    # ------------------------------------------------------------------
    # 重放路径
    # ------------------------------------------------------------------
    def _replay(self, tool: ToolContract, args: Dict[str, Any],
                fp: ToolFingerprint, trace_id: str) -> ToolResult:
        if tool.purity == ToolPurity.PURE:
            # pure：重放 = 重算，安全且无需读回旧结果。
            output = tool.handler(**args)
            self.event_log.append(flow_events.TOOL_REPLAY_SKIPPED, {
                "tool": tool.name, "fingerprint": fp.combined_hash,
                "reason": "pure_recomputed",
                "output_hash": _output_hash(output),
                "trace_id": trace_id,
            })
            return ToolResult(ok=True, output=output,
                              fingerprint=fp.combined_hash,
                              replay_skipped=True)

        policy = tool.replay_policy
        if policy == ToolReplayPolicy.IDEMPOTENT_KEY:
            # 外部已声明幂等键，重复执行安全；仍写完整审计事件。
            return self._execute_fresh(tool, args, fp, trace_id)

        if policy == ToolReplayPolicy.EXECUTED_RECORD:
            record = self._find_executed_record(fp.combined_hash)
            if record is None:
                return self._reject_replay(
                    tool, fp, trace_id, "no_executed_record")
            self.event_log.append(flow_events.TOOL_REPLAY_SKIPPED, {
                "tool": tool.name, "fingerprint": fp.combined_hash,
                "reason": "executed_record_hit",
                "source_event_hash": record.content_hash,
                "output_hash": record.payload.get("output_hash", ""),
                "trace_id": trace_id,
            })
            return ToolResult(ok=True,
                              output=record.payload.get("output"),
                              fingerprint=fp.combined_hash,
                              replay_skipped=True)

        return self._reject_replay(tool, fp, trace_id, "unreplayable")

    def _reject_replay(self, tool: ToolContract, fp: ToolFingerprint,
                       trace_id: str, reason: str) -> ToolResult:
        self.event_log.append(flow_events.TOOL_REPLAY_REJECTED, {
            "tool": tool.name, "fingerprint": fp.combined_hash,
            "purity": getattr(tool.purity, "value", str(tool.purity)),
            "replay_policy": getattr(
                tool.replay_policy, "value", str(tool.replay_policy)),
            "reason": reason, "trace_id": trace_id,
        })
        return ToolResult(
            ok=False, fingerprint=fp.combined_hash,
            error=f"工具 {tool.name} 禁止重放: {reason}")

    def _find_executed_record(self, fingerprint: str):
        """从事件流读回已固化结果（事件流是权威，不是内存缓存）。"""
        for ev in self.event_log.get_events():
            if (ev.event_type == flow_events.TOOL_COMPLETED
                    and ev.payload.get("fingerprint") == fingerprint):
                return ev
        return None

    # ------------------------------------------------------------------
    # 首次执行路径
    # ------------------------------------------------------------------
    def _execute_fresh(self, tool: ToolContract, args: Dict[str, Any],
                       fp: ToolFingerprint, trace_id: str) -> ToolResult:
        invoked = self.event_log.append(flow_events.TOOL_INVOKED, {
            "tool": tool.name,
            "fingerprint": fp.combined_hash,
            "impl_hash": fp.impl_hash,
            "version": int(tool.version),
            "purity": getattr(tool.purity, "value", str(tool.purity)),
            "replay_policy": getattr(
                tool.replay_policy, "value", str(tool.replay_policy)),
            "args_hash": hashlib.sha256(
                canonical_json(args).encode()).hexdigest(),
            "trace_id": trace_id,
        })

        try:
            output = tool.handler(**args)
        except Exception as e:
            # 基础设施失败：不构成一次试验，不产生 N，走重试/降级。
            self.event_log.append(flow_events.TOOL_INFRA_FAILURE, {
                "tool": tool.name,
                "fingerprint": fp.combined_hash,
                "invoked_event_hash": invoked.content_hash,
                "error": f"{type(e).__name__}: {e}",
                "failure_type": TOOL_INFRA,
                "counted_in_n": False,
                "trace_id": trace_id,
            })
            return ToolResult(
                ok=False, fingerprint=fp.combined_hash,
                error=f"{type(e).__name__}: {e}",
                failure_type=TOOL_INFRA,
            )

        trial_hids = self._account_trials(tool, fp, trace_id)
        result_hash = _output_hash(output)
        completed = self.event_log.append(flow_events.TOOL_COMPLETED, {
            "tool": tool.name,
            "fingerprint": fp.combined_hash,
            "invoked_event_hash": invoked.content_hash,
            "output_hash": result_hash,
            "output": _json_safe(output),
            "trials_accounted": len(trial_hids),
            "trial_hids": trial_hids,
            "trace_id": trace_id,
        })

        if tool.is_mcp:
            # MCP 是事件流之外的执行权：请求/响应必须落事件流。
            self.event_log.append(flow_events.MCP_CALL_AUDITED, {
                "tool": tool.name,
                "fingerprint": fp.combined_hash,
                "request_event_hash": invoked.content_hash,
                "response_event_hash": completed.content_hash,
                "response_hash": result_hash,
                "trace_id": trace_id,
                "external_stateful": bool(tool.external_stateful),
            })

        return ToolResult(
            ok=True, output=output, fingerprint=fp.combined_hash,
            trial_hids=tuple(trial_hids),
        )

    def _account_trials(self, tool: ToolContract, fp: ToolFingerprint,
                        trace_id: str) -> List[str]:
        """按注册期声明的 internal_trials 由系统派生 N。

        绝不读取工具返回值里的 counted_in_n —— 工具是生产者，不得自报。
        """
        n = max(0, int(tool.internal_trials or 0))
        if n == 0 or self.trial_counter is None:
            return []
        prefix = f"{tool.name}:{fp.combined_hash[:12]}"
        batch_id = f"tool:{prefix}"
        hids: List[str] = []
        for idx in range(1, n + 1):
            hid = f"{prefix}:trial{idx}"
            self.trial_counter.record(
                batch_id, hid, ScreeningLevel.BACKTESTED,
                cluster_id=hid,
                provenance={
                    "source": "tool_internal_trials",
                    "tool": tool.name,
                    "fingerprint": fp.combined_hash,
                    "trace_id": trace_id,
                },
            )
            hids.append(hid)
        self.event_log.append(flow_events.TOOL_TRIAL_ACCOUNTING, {
            "tool": tool.name,
            "fingerprint": fp.combined_hash,
            "batch_id": batch_id,
            "declared_trials": n,
            "counted": len(hids),
            "source": "contract_declared",
            "self_reported_ignored": True,
            "trial_hids": hids,
            "trace_id": trace_id,
        })
        return hids


__all__ = ["ToolExecutor", "TOOL_INFRA"]

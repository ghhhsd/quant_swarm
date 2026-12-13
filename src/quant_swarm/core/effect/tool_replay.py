"""B 类工具 Effect 判定层（Q73 设计稿 §3.3，Q83 第 4 步接线）。

**复用优先**：三选一重放语义本体完整存在于 ``core/tool/executor.py`` 的
``ToolExecutor._replay()``（pure 重算 / idempotent_key 重执行 / executed_record
读回 / unreplayable 拒绝），本模块**不重造**这四个分支——只在它外面加一层
Effect 命中判定（与第 2/3 步的 LLM/N 步对称）：

- **未命中**：RESUME 走 ``_execute_fresh`` 并把 ``_effect`` 原子并入
  ``TOOL_COMPLETED`` 那一次 append（记账与 Effect 同落，无崩溃窗口）；
  READ_ONLY 抛 ``ToolReplayStop``，零 append 零副作用。
- **命中**：RESUME 委托 ``ToolExecutor._replay()``（完整复用四分支语义）
  并写 ``EFFECT_REPLAYED(kind=TOOL)``；READ_ONLY 统一读回固化 output、
  不重算不重执行、零 append（只读纪律优先于 pure 的"重算"语义）。

**落点修正（相对设计稿 §3.3）**：核查发现 Saga 主链并不调用
``ToolExecutor``——L4 走 ``sandbox.executor``（FactorEvaluator），唯一的
``ToolExecutor.execute()`` 调用点在已弃用的 ``runtime_engine.py:146``。
故本步与前 3 步一致：接在组件层的可选 ``replay_context`` 上，默认
None = 零行为变更；Saga 12 步本体不动（见设计稿 §5 落点注记）。

**双模式同源**：RESUME/READ_ONLY 调同一个 ``resolve_tool_replay``；唯一
分叉在调用方拿到 ``ToolReplayDecision`` 后的处置。键含 impl_hash / 依赖 /
数据快照（经 ``ToolFingerprint.combined_hash``），任一变更即换键，不复用
旧结果。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from quant_swarm.core import events as flow_events
from quant_swarm.core.effect.event_meta import read_effect
from quant_swarm.core.effect.key import compute_effect_key
from quant_swarm.core.effect.llm_replay import READ_ONLY, RESUME
from quant_swarm.core.effect.state import EffectRecord, ExecutionState

TOOL_OP = "tool.execute"


class ToolReplayError(RuntimeError):
    """工具 Effect 读回判定失败（键元数据缺失、读回分叉）。"""


class ToolReplayStop(ToolReplayError):
    """READ_ONLY 模式工具 Effect 未命中：停止，绝不执行工具（零 append）。"""


@dataclass
class ToolReplayContext:
    """挂在 ``ToolExecutor`` 上的可选 Effect 上下文；默认 None = 零行为变更。

    ``state`` 由调用方从事件流 ``ExecutionState.from_events(events, run_id)``
    构造并注入；``event_log`` 只用于命中后读回 ``TOOL_COMPLETED`` 固化结果
    （只读查询，不 append）。本模块不自己改写事件流。
    """
    run_id: str
    state: ExecutionState
    event_log: Any
    mode: str = RESUME

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ToolReplayError("run_id 不能为空（per-run 隔离 Q56）")
        if self.mode not in (RESUME, READ_ONLY):
            raise ToolReplayError(f"非法 replay mode: {self.mode!r}")
        if self.state.run_id != self.run_id:
            raise ToolReplayError(
                f"state.run_id={self.state.run_id!r} 与 ctx.run_id="
                f"{self.run_id!r} 不一致（跨 run 污染）")


def compute_tool_effect_key(
    ctx: ToolReplayContext,
    *,
    tool_name: str,
    tool_fp: Any,
) -> str:
    """计算工具 Effect 键（调用前可算，resume 同源重算）。

    ``tool_fp.combined_hash`` 已含 impl_hash + dependency_versions +
    data_snapshot_version + args_hash + purity + replay_policy（见
    ``core/tool/fingerprint.py``），任一变更即换键；``impl_fp`` 单列一维，
    与键结构 §3.1 一致。工具是确定性治理角色，无 provider 维度。
    """
    return compute_effect_key(
        kind="TOOL",
        op=TOOL_OP,
        scope={"run_id": ctx.run_id},
        params={
            "tool": tool_name,
            "fingerprint": tool_fp.combined_hash,
        },
        impl_fp=tool_fp.impl_hash,
        provider_fp="",
    )


@dataclass(frozen=True)
class ToolReplayDecision:
    """一次工具 Effect 的读回判定结果。

    hit=True 时 ``output`` 是从 ``TOOL_COMPLETED`` 事件 payload 读回的固化
    结果（已经过 ``_json_safe``），``record`` 是命中的 EffectRecord。
    hit=False 时 ``reason`` 说明原因（``no_effect`` / ``tool_result_missing``）。
    """
    hit: bool
    reason: str
    record: Optional[EffectRecord] = None
    output: Any = None
    event_ref: str = ""

    @property
    def tool_fp(self) -> str:
        return self.record.fp if self.record else ""


def resolve_tool_replay(
    ctx: ToolReplayContext,
    effect_key: str,
    tool_fp: str,
) -> ToolReplayDecision:
    """同源判定：投影命中 → 从 TOOL_COMPLETED 事件读回固化 output。纯函数，零 append。

    Effect 投影有记录但事件读不回 → 按未命中重做并留痕，不静默放行（Q75
    同口径）。事件读回按 ``_effect.effect_key`` 匹配，天然 per-run 隔离
    （键已含 run_id）。
    """
    record = ctx.state.lookup(effect_key, tool_fp)
    if record is None:
        return ToolReplayDecision(hit=False, reason="no_effect")
    events: List[Any] = ctx.event_log.query(flow_events.TOOL_COMPLETED)
    for event in events:
        meta = read_effect(event.payload)
        if not meta or meta.get("effect_key") != effect_key:
            continue
        if "output" not in event.payload:
            return ToolReplayDecision(
                hit=False, reason="tool_result_missing",
                record=record, event_ref=event.content_hash)
        return ToolReplayDecision(
            hit=True, reason="hit", record=record,
            output=event.payload["output"], event_ref=event.content_hash)
    return ToolReplayDecision(
        hit=False, reason="tool_result_missing", record=record)


@dataclass(frozen=True)
class ToolEffectMeta:
    """首次执行时原子并入 ``TOOL_COMPLETED`` 的 Effect 元数据 + scope。

    ``fp`` 用工具指纹（调用前可算，resume 同源重算），与
    ``compute_tool_effect_key`` 的判定维度一致；scope 显式持 run_id（Q56）。
    """
    run_id: str
    effect_key: str
    tool_fp: str

    @property
    def scope(self) -> Dict[str, str]:
        return {"run_id": self.run_id}

    def to_payload(self) -> Dict[str, Any]:
        from quant_swarm.core.effect.event_meta import build_effect_payload
        return build_effect_payload(
            self.effect_key, kind="TOOL", op=TOOL_OP, fp=self.tool_fp,
        )


__all__ = [
    "TOOL_OP", "ToolReplayError", "ToolReplayStop", "ToolReplayContext",
    "ToolReplayDecision", "ToolEffectMeta", "compute_tool_effect_key",
    "resolve_tool_replay", "READ_ONLY", "RESUME",
]

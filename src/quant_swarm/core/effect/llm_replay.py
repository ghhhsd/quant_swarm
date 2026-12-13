"""A 类 LLM Effect 读回（Q72/Q73 设计稿 §3.2，第 2 步：L2 五 agent + L7 reflector）。

**落点纪律**：L2 的 LLM 调用全部汇聚到 ``AuditedLLMClient.complete()``
（``base_agent.py:193`` → ``complete_sync`` → ``complete``），编排层看不到单次
调用；且 ``complete()`` 已把 ``resp_ref`` / ``fingerprint`` / ``request_fingerprint``
落进 ``LLM_CALL_COMPLETED``——读回的底座已在事件流 + 快照里。故读回判定放在
**客户端层**（一次覆盖 L2 五 agent + L7 reflector + L1 narrator），本模块只提供
与客户端解耦的纯判定函数，真正的 append 与响应还原由调用方（AuditedLLMClient）
按模式决定。

**内容寻址口径**（自洽，避免「键可算但查不中」）：
- ``effect_key`` = hash(kind=LLM, op, scope={run_id}, params={request_fp},
  impl_fp, provider_fp)。``request_fp`` 是调用前的 ``RequestFingerprint.combined_hash``
  （含 provider + 配置 model + messages + params + schema），resume 时可重算。
- ``_effect.fp`` = 同一个 ``request_fp``（**请求指纹**，非响应后才知道的 fp_eff），
  故 ``ExecutionState.lookup(key, request_fp)`` 能在响应发出前命中。
- 快照正文由 ``SnapshotStore.put_response(fp_eff, ...)`` append-only 写入，文件名
  前缀携带响应指纹 fp_eff；响应指纹的完整性由 append-only + 路径唯一保证，
  读回时另校验快照结构（及可选内嵌 fingerprint 与 record.fp 一致）。

**命中条件**（设计稿 §3.2）：
1. ``ExecutionState.lookup(effect_key, request_fp)`` 命中（键内容寻址、fp 一致）；
2. ``result_ref`` 非空且 ``snapshot_store.load(ref)`` 成功、结果是 dict；
3. 快照内嵌 fingerprint（若存在）与 EffectRecord.fp 一致（防篡改/分叉）。

**双模式同源**（§4）：RESUME 与 READ_ONLY 调同一个 ``resolve_llm_replay``；唯一
分叉在调用方拿到 ``ReplayDecision`` 后：RESUME 未命中则执行 + 落事件 + 写
``EFFECT_REPLAYED``，READ_ONLY 未命中则停止 + 零 append。未命中窗口（请求已发
响应未落盘）按 Q75 重做 + ``LLM_CALL_REDO`` 留痕。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

from quant_swarm.core.effect.key import compute_effect_key
from quant_swarm.core.effect.state import EffectRecord, ExecutionState

# 快照正文里可选承载指纹的键（若存在则与 record.fp 校验）。
RESP_FP_KEY = "fingerprint"

# L2/L7 LLM 调用的 Effect 操作名（内容寻址 op 维度）。
LLM_OP = "llm.complete"

# 客户端实现的默认 impl 指纹（换实现版本时手工提升 → 键变化 → 不复用旧响应）。
DEFAULT_IMPL_FP = "audited_complete_v1"

RESUME = "RESUME"
READ_ONLY = "READ_ONLY"


class LLMReplayError(RuntimeError):
    """读回判定/还原失败（键元数据不完整、快照分叉）。"""


class LLMReplayStop(LLMReplayError):
    """READ_ONLY 模式未命中：停止，绝不发请求（设计稿 §3.2）。"""


@dataclass
class LLMReplayContext:
    """挂在 AuditedLLMClient 上的可选读回上下文；默认 None = 零行为变更。

    ``state`` 由调用方从事件流 ``ExecutionState.from_events(events, run_id)``
    构造并注入；本模块不自己读事件流，保持与真相源的单向依赖。
    """
    run_id: str
    state: ExecutionState
    mode: str = RESUME
    impl_fp: str = DEFAULT_IMPL_FP

    def __post_init__(self) -> None:
        if not self.run_id:
            raise LLMReplayError("run_id 不能为空（per-run 隔离 Q56）")
        if self.mode not in (RESUME, READ_ONLY):
            raise LLMReplayError(f"非法 replay mode: {self.mode!r}")
        if self.state.run_id != self.run_id:
            raise LLMReplayError(
                f"state.run_id={self.state.run_id!r} 与 ctx.run_id="
                f"{self.run_id!r} 不一致（跨 run 污染）")


def compute_llm_effect_key(
    ctx: LLMReplayContext,
    *,
    request_fp: str,
    provider: str,
    effective_model: str,
) -> str:
    """计算 LLM Effect 键（调用前可算，resume 同源重算）。

    provider_fp 编码 provider + 配置期 model：换 provider/服务端主版本 = 不同键。
    ``trace_id``（每次现生成的 uuid）是纯观测噪音，故意不进键。
    """
    return compute_effect_key(
        kind="LLM",
        op=LLM_OP,
        scope={"run_id": ctx.run_id},
        params={"request_fp": request_fp},
        impl_fp=ctx.impl_fp,
        provider_fp=f"{provider}:{effective_model}",
    )


@dataclass(frozen=True)
class ReplayDecision:
    """一次 LLM Effect 的读回判定结果。

    hit=True 时 ``response`` 是可还原成 LLMResponse 的快照正文 dict，
    ``record`` 是命中的 EffectRecord。hit=False 时 ``reason`` 说明未命中原因
    （``no_effect`` / ``no_result_ref`` / ``snapshot_load_failed`` /
    ``snapshot_not_mapping`` / ``fingerprint_mismatch``）。
    """
    hit: bool
    reason: str
    record: Optional[EffectRecord] = None
    response: Optional[Dict[str, Any]] = None

    @property
    def result_ref(self) -> str:
        return self.record.result_ref if self.record else ""


def resolve_llm_replay(
    state: ExecutionState,
    effect_key: str,
    request_fp: str,
    snapshot_store: Any,
) -> ReplayDecision:
    """同源判定：从投影查 Effect → 读回快照 → 校验指纹。纯函数，零 append。"""
    record = state.lookup(effect_key, request_fp)
    if record is None:
        return ReplayDecision(hit=False, reason="no_effect")
    if not record.result_ref:
        return ReplayDecision(hit=False, reason="no_result_ref", record=record)
    try:
        response = snapshot_store.load(record.result_ref)
    except Exception as e:  # 文件缺失/损坏 → 按未命中重做（Q75），不静默吞
        return ReplayDecision(
            hit=False, reason=f"snapshot_load_failed: {type(e).__name__}",
            record=record)
    if not isinstance(response, dict):
        return ReplayDecision(hit=False, reason="snapshot_not_mapping", record=record)

    snap_fp = response.get(RESP_FP_KEY)
    if snap_fp is not None and snap_fp != record.fp:
        return ReplayDecision(hit=False, reason="fingerprint_mismatch", record=record)
    return ReplayDecision(hit=True, reason="hit", record=record, response=response)


def effect_meta_from_replay(
    decision: ReplayDecision,
    effect_key: str,
    request_fp: str,
) -> Optional[Dict[str, Any]]:
    """命中读回时构造 ``_effect`` 元数据（供 RESUME 写 EFFECT_REPLAYED）。

    READ_ONLY 模式调用方不得调用本函数（零 append 纪律）。
    """
    if not decision.hit or decision.record is None:
        return None
    return {
        "effect_key": effect_key,
        "kind": "LLM",
        "op": LLM_OP,
        "fp": request_fp,
        "result_ref": decision.result_ref,
        "replayed": True,
    }


__all__ = [
    "LLM_OP", "RESP_FP_KEY", "DEFAULT_IMPL_FP", "RESUME", "READ_ONLY",
    "LLMReplayError", "LLMReplayStop", "LLMReplayContext", "ReplayDecision",
    "compute_llm_effect_key", "resolve_llm_replay", "effect_meta_from_replay",
]

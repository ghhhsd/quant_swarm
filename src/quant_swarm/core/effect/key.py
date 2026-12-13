"""Effect 内容寻址键（Q73 设计稿 §3.1，Q74–Q77 拍板口径）。

一个 Effect = 一个不可自动重算的动作（LLM 调用 / effectful 工具 / 外部状态写 /
事件 append）。键由**内容**派生，不含步序号——同一操作在恢复后仍映射到同一个键，
这是「只读重建与断点续跑同源 fold」的前提（Q58 白板三原则）。

键结构（规范化 JSON → sha256）：
    kind        LLM / TOOL / STATE_WRITE / EVENT_APPEND
    op          具体操作，如 "llm.complete" / "gov.record_trial"
    scope       run_id / round_idx / hid / batch_id（只取标量，禁止服务对象）
    params      规范化入参（排除时间戳/request_id 等纯标识噪音）
    impl_fp     实现版本哈希
    provider_fp provider + 服务端实际版本；确定性角色留空

纪律：
- 不含 step 序号：步号变化不得改变键（可失败断言）。
- provider 维度进键：换 provider 或服务端版本 = 不同 Effect（provider 纪律）。
- 不可序列化入参显式拒绝，不静默跳过（无隐式行为红线）。
- ``seed`` **不**列为噪音：确定性 seed 影响输出，必须进键；被排除的只有
  纯观测性时间戳与每次调用都不同的 request/nonce 标识。
"""
from __future__ import annotations

import hashlib
from typing import Any, Dict, Mapping

from quant_swarm.core.invariant.hash import canonical_json

EFFECT_KINDS = ("LLM", "TOOL", "STATE_WRITE", "EVENT_APPEND")
SCOPE_KEYS = ("run_id", "round_idx", "hid", "batch_id")

# 纯观测噪音：不进键。seed 故意不在其中（见模块 docstring）。
NOISE_PARAM_KEYS = frozenset({
    "timestamp", "created_at", "started_at", "ended_at", "elapsed",
    "request_id", "call_id", "nonce", "trace_id",
})


class EffectKeyError(ValueError):
    """Effect 键构造失败（非法 kind / 不可序列化入参 / 非标量 scope）。"""


def _normalize(value: Any, path: str) -> Any:
    """递归规范化：只保留 JSON 可表示结构，噪音键剔除，其余原样返回。

    不可序列化对象（panel/llm/client 等服务对象）显式抛错，不静默丢弃——
    静默丢弃会让键"看起来相同"但实际输入不同，是隐式行为。
    """
    if isinstance(value, dict):
        return {
            k: _normalize(v, f"{path}.{k}")
            for k, v in value.items()
            if k not in NOISE_PARAM_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [_normalize(v, f"{path}[{i}]") for i, v in enumerate(value)]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise EffectKeyError(
        f"Effect 键入参 {path} 不可序列化: {type(value).__name__}；"
        f"服务对象是调用上下文，不得进 Effect 键"
    )


def compute_effect_key(
    kind: str,
    op: str,
    scope: Mapping[str, Any],
    params: Mapping[str, Any],
    impl_fp: str,
    provider_fp: str = "",
) -> str:
    """计算 Effect 内容寻址键（sha256 hex）。

    Args:
        kind: 四选一，见 ``EFFECT_KINDS``。
        op: 具体操作名，如 ``llm.complete``。
        scope: 只允许 ``SCOPE_KEYS`` 内的标量；run_id 必填。
        params: 规范化入参；时间戳/request_id 等纯标识噪音自动剔除。
        impl_fp: 实现版本哈希（空串视为未声明，调用方责任）。
        provider_fp: provider + 服务端实际版本；确定性角色留空。
    """
    if kind not in EFFECT_KINDS:
        raise EffectKeyError(
            f"非法 Effect kind: {kind!r}；允许 {EFFECT_KINDS}")
    if not op or not isinstance(op, str):
        raise EffectKeyError(f"Effect op 必须是非空字符串，实际 {op!r}")
    scope_in = dict(scope or {})
    if "run_id" not in scope_in or not scope_in["run_id"]:
        raise EffectKeyError("Effect scope 缺少 run_id（Q56：无 scope 的事件无法隔离）")
    bad_scope = set(scope_in) - set(SCOPE_KEYS)
    if bad_scope:
        raise EffectKeyError(
            f"Effect scope 含非法键 {sorted(bad_scope)}；允许 {SCOPE_KEYS}")
    for k, v in scope_in.items():
        if v is not None and not isinstance(v, (str, int, float, bool)):
            raise EffectKeyError(
                f"Effect scope.{k} 必须是标量，实际 {type(v).__name__}")

    payload = {
        "kind": kind,
        "op": op,
        "scope": scope_in,
        "params": _normalize(dict(params or {}), "params"),
        "impl_fp": impl_fp,
        "provider_fp": provider_fp,
    }
    return hashlib.sha256(
        canonical_json(payload).encode("utf-8")).hexdigest()


__all__ = [
    "EFFECT_KINDS", "SCOPE_KEYS", "NOISE_PARAM_KEYS", "EffectKeyError",
    "compute_effect_key",
]

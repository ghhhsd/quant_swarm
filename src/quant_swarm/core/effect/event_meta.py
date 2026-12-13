"""Effect 元数据的事件承载（Q73 设计稿 §3.5）。

事件是唯一事实源，Effect 的命中判定信息必须进事件哈希链才有审计效力。
沿用 ``Event._SCOPE_KEY`` 的做法：用 payload 保留键 ``_effect`` 承载元数据，
而不是给 Event 加顶层字段——顶层字段脱离 ``ChainVerifier.compute_hash``
覆盖范围（可被篡改而不破坏链）。

``run_id`` 仍走 ``Event.SCOPE_FIELDS``（``_scope`` 保留键），``_effect``
只放 Effect 专属元数据。两者互不污染：通用 scope 过滤（session/user/tenant/
run_id）语义不变，历史事件无 ``_effect`` 键时等效于"非 Effect 事件"。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from quant_swarm.core.effect.key import EFFECT_KINDS, EffectKeyError

_EFFECT_KEY = "_effect"


class EffectMetaError(ValueError):
    """Effect 元数据结构非法。"""


def build_effect_payload(
    effect_key: str,
    kind: str,
    op: str,
    fp: str,
    *,
    result_ref: str = "",
    replayed: bool = False,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """构造 ``_effect`` 元数据 dict，供调用方并入事件 payload。

    Args:
        effect_key: ``compute_effect_key`` 的输出。
        kind/op: 与键构造同源（测试断言一致，防"键与元数据分叉"）。
        fp: 结果指纹（LLM resp_fp / 工具 output_fp / 状态写 ref_fp）。
        result_ref: 结果落点引用（.snapshots/*.json 路径或事件 ref）。
        replayed: 该事件是否是一次命中读回标记（只读模式不写任何事件）。
        extra: 附加审计字段，不得覆盖保留字段。
    """
    if kind not in EFFECT_KINDS:
        raise EffectKeyError(
            f"非法 Effect kind: {kind!r}；允许 {EFFECT_KINDS}")
    if not effect_key or not isinstance(effect_key, str):
        raise EffectMetaError("effect_key 必须是非空字符串")
    reserved = {"effect_key", "kind", "op", "fp", "result_ref", "replayed"}
    extra_in = dict(extra or {})
    collision = reserved & set(extra_in)
    if collision:
        raise EffectMetaError(f"extra 不得覆盖保留字段: {sorted(collision)}")
    meta = {
        "effect_key": effect_key,
        "kind": kind,
        "op": op,
        "fp": fp,
        "result_ref": result_ref,
        "replayed": bool(replayed),
    }
    meta.update(extra_in)
    return meta


def attach_effect(payload: Dict[str, Any], meta: Dict[str, Any]) -> Dict[str, Any]:
    """返回带 ``_effect`` 的新 payload dict（不改变入参）。

    不直接改原 dict：append 侧已有"scope 时复制 payload"的约定，
    这里保持同样的不可变风格，便于测试纯函数性。
    """
    out = dict(payload)
    out[_EFFECT_KEY] = dict(meta)
    return out


def read_effect(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """读取事件 payload 中的 Effect 元数据；历史事件无此键返回 None。"""
    raw = payload.get(_EFFECT_KEY)
    return dict(raw) if isinstance(raw, dict) else None


__all__ = [
    "_EFFECT_KEY", "EffectMetaError", "build_effect_payload",
    "attach_effect", "read_effect",
]

"""Effect 记账骨架（Q73–Q78）：内容寻址键 + 事件元数据 + 只读投影。

本包只提供骨架能力，**不接任何 Saga 步骤**（Q73 落地顺序第 1 步：零行为变更）。
真相源仍是 append-only 事件流；ExecutionState 是可丢弃的只读投影。
"""
from quant_swarm.core.effect.key import (
    EFFECT_KINDS, SCOPE_KEYS, NOISE_PARAM_KEYS, EffectKeyError,
    compute_effect_key,
)
from quant_swarm.core.effect.event_meta import (
    EffectMetaError, build_effect_payload, attach_effect, read_effect,
)
from quant_swarm.core.effect.state import (
    EffectProjectionError, DuplicateEffectError, EffectFingerprintMismatch,
    EffectRecord, ExecutionState,
)

__all__ = [
    "EFFECT_KINDS", "SCOPE_KEYS", "NOISE_PARAM_KEYS", "EffectKeyError",
    "compute_effect_key", "EffectMetaError", "build_effect_payload",
    "attach_effect", "read_effect", "EffectProjectionError",
    "DuplicateEffectError", "EffectFingerprintMismatch", "EffectRecord",
    "ExecutionState",
]

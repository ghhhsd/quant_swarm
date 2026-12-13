"""Effect 记账 + A 类 LLM 读回（Q73–Q80）。

真相源是 append-only 事件流；ExecutionState 是可丢弃的只读投影。
第 1 步骨架（Q79）：内容寻址键 + 事件元数据 + 只读投影，零行为变更。
第 2 步（Q80）：``llm_replay`` 同源判定，接在 AuditedLLMClient 的可选
replay context 上（默认 None = 零行为变更）。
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
from quant_swarm.core.effect.llm_replay import (
    LLM_OP, RESP_FP_KEY, DEFAULT_IMPL_FP, RESUME, READ_ONLY,
    LLMReplayError, LLMReplayStop, LLMReplayContext, ReplayDecision,
    compute_llm_effect_key, resolve_llm_replay, effect_meta_from_replay,
)

__all__ = [
    "EFFECT_KINDS", "SCOPE_KEYS", "NOISE_PARAM_KEYS", "EffectKeyError",
    "compute_effect_key", "EffectMetaError", "build_effect_payload",
    "attach_effect", "read_effect", "EffectProjectionError",
    "DuplicateEffectError", "EffectFingerprintMismatch", "EffectRecord",
    "ExecutionState", "LLM_OP", "RESP_FP_KEY", "DEFAULT_IMPL_FP",
    "RESUME", "READ_ONLY", "LLMReplayError", "LLMReplayStop",
    "LLMReplayContext", "ReplayDecision", "compute_llm_effect_key",
    "resolve_llm_replay", "effect_meta_from_replay",
]

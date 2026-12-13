"""Effect 记账 + A 类 LLM 读回 + B 类工具 + C 类 N 计数拦截（Q73–Q83）。

真相源是 append-only 事件流；ExecutionState 是可丢弃的只读投影。
第 1 步骨架（Q79）：内容寻址键 + 事件元数据 + 只读投影，零行为变更。
第 2 步（Q80）：``llm_replay`` 同源判定，接在 AuditedLLMClient 的可选
replay context 上（默认 None = 零行为变更）。
第 3 步（Q81）：``trial_replay`` N 计数幂等，接在 GovernanceLayer 门面的
可选 replay context 上（默认 None = 零行为变更）。
第 4 步（Q83）：``tool_replay`` B 类工具判定，接在 ToolExecutor 的可选
replay context 上（默认 None = 零行为变更），复用既有三选一语义。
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
from quant_swarm.core.effect.trial_replay import (
    TRIAL_OP, DEFAULT_TRIAL_IMPL_FP, TrialReplayError, TrialReplayStop,
    TrialReplayContext, TrialReplayDecision, TrialEffectMeta,
    compute_trial_effect_key, resolve_trial_replay,
)
from quant_swarm.core.effect.tool_replay import (
    TOOL_OP, ToolReplayError, ToolReplayStop, ToolReplayContext,
    ToolReplayDecision, ToolEffectMeta,
    compute_tool_effect_key, resolve_tool_replay,
)
from quant_swarm.core.effect.recovery import (
    REPLAY_MODES, ReplayContextError, ReplayContexts,
)
from quant_swarm.core.effect.read_only_log import (
    DETACHED_PREFIX, ReadOnlyEventLog,
)
from quant_swarm.core.effect.state_replay import (
    DEFAULT_STATE_IMPL_FP, FSM_OP, SKILL_OP, MEMORY_OP, STATE_WRITE_OPS,
    StateWriteReplayError, StateWriteReplayStop, StateWriteReplayContext,
    StateWriteReplayDecision, StateWriteEffectMeta, StateWriteGate,
    compute_state_write_effect_key, resolve_state_write_replay,
    replay_marker_payload, begin_state_write,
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
    "TRIAL_OP", "DEFAULT_TRIAL_IMPL_FP", "TrialReplayError",
    "TrialReplayStop", "TrialReplayContext", "TrialReplayDecision",
    "TrialEffectMeta", "compute_trial_effect_key", "resolve_trial_replay",
    "TOOL_OP", "ToolReplayError", "ToolReplayStop", "ToolReplayContext",
    "ToolReplayDecision", "ToolEffectMeta",
    "compute_tool_effect_key", "resolve_tool_replay",
    "REPLAY_MODES", "ReplayContextError", "ReplayContexts",
    "DEFAULT_STATE_IMPL_FP", "FSM_OP", "SKILL_OP", "MEMORY_OP",
    "STATE_WRITE_OPS", "StateWriteReplayError", "StateWriteReplayStop",
    "StateWriteReplayContext", "StateWriteReplayDecision",
    "StateWriteEffectMeta", "StateWriteGate",
    "compute_state_write_effect_key", "resolve_state_write_replay",
    "replay_marker_payload", "begin_state_write",
    "ReadOnlyEventLog", "DETACHED_PREFIX",
]

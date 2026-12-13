"""C 类外部状态写 Effect 判定层（Q73 设计稿 §3.4，§5 第 5 步）。

**三类真实落点（先核查代码、不照搬设计稿早期措辞）**：

| 子类 | 组件 | 写口 | 事件 |
|---|---|---|---|
| FSM 迁移 | ``FactorLifecycleManager`` | ``_transition`` / register | ``FACTOR_STATE_TRANSITION`` / ``FACTOR_WEIGHT_UPDATED`` |
| skill 状态机 | ``SkillStore`` | draft/accept/commit/reject | ``SKILL_DRAFT`` / ``SKILL_ACCEPTED`` / ``SKILL_COMMITTED`` / ``SKILL_REJECTED`` |
| 三层记忆 | ``SessionManager`` | append_working/session/long_term_memory | ``MEMORY_RECORDED`` |

设计稿 §3.4 写的 ``LIFECYCLE_*`` 与弃用的 ``SharedMemory`` 均与实码不符，
按上表修正：FSM 事件是 ``FACTOR_STATE_TRANSITION``，记忆走 ``SessionManager``
（``MEMORY_RECORDED``）。

**与 A/B/N 类的本质差异——命中即跳过，无读回值**：
LLM 要读回 response 继续喂下游、Trial 要读回 TrialRecord、Tool 要读回 output；
C 类的副作用是"把状态投影写进事件流"，组件本身在恢复时也从事件流 rebuild，
所以命中时**压根不再执行写口**（不迁移 FSM、不调 skill 状态机、不 append 记忆），
无需从事件读回任何值供下游。这使得 ``resolve_state_write_replay`` 只需查投影，
不碰 event_log——保持与事实源的单向只读依赖。

**幂等键**：kind=STATE_WRITE；op 由调用方给具体动作（``lifecycle.transition`` /
``skill_store.write`` / ``memory.append``）；scope 只放 run_id（fid/session_id 等非
白名单标识放 params）；params 只放稳定身份（fid / 目标状态 / layer / role）；
reason / started_at / 时间戳等噪音由 ``compute_effect_key`` 剔除。impl_fp 默认
``state_write_v1``；确定性写无 provider 维度。

**双模式同源**：RESUME/READ_ONLY 共用 ``resolve_state_write_replay``；唯一分叉在
调用方处置——命中：RESUME 写 ``EFFECT_REPLAYED`` 留痕后跳过副作用，READ_ONLY
静默跳过、零 append；未命中：RESUME 执行并把 ``_effect`` 原子并入写口那次 append，
READ_ONLY 抛 ``StateWriteReplayStop``（零 append、零副作用）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

from quant_swarm.core.effect.event_meta import build_effect_payload
from quant_swarm.core.effect.key import compute_effect_key
from quant_swarm.core.effect.llm_replay import READ_ONLY, RESUME
from quant_swarm.core.effect.state import EffectRecord, ExecutionState

DEFAULT_STATE_IMPL_FP = "state_write_v1"

# 三类 C 动作的 op 名（调用方也可传自定义 op，如更细的子动作）。
FSM_OP = "lifecycle.transition"
SKILL_OP = "skill_store.write"
MEMORY_OP = "memory.append"
STATE_WRITE_OPS = (FSM_OP, SKILL_OP, MEMORY_OP)

# C 类描述字段——不是身份，恢复重算时可能不同，不能进幂等键。
# 通用 NOISE_PARAM_KEYS（compute_effect_key 内剔除）只覆盖时间戳/request_id；
# 这里补上状态写专属的 reason / 观测值 / 判据，避免"换个理由就换键"导致恢复
# 永远不命中（幂等语义是"这次状态写发生过"，而非"描述文本完全一致"）。
STATE_PARAM_NOISE = frozenset({
    "reason", "from_state", "oos_sharpe", "oos_ic",
    "capacity_status", "weight_multiplier", "threshold",
    "started_at", "ended_at", "timestamp",
})


class StateWriteReplayError(RuntimeError):
    """C 类状态写 Effect 判定失败（跨 run / 非法 mode / 元数据缺失）。"""


class StateWriteReplayStop(StateWriteReplayError):
    """READ_ONLY 模式状态写 Effect 未命中：停止，绝不执行副作用（零 append）。"""


@dataclass
class StateWriteReplayContext:
    """挂在三类组件上的可选 Effect 上下文；默认 None = 零行为变更。

    ``state`` 由调用方从事件流 ``ExecutionState.from_events(...)`` 构造后注入，
    本模块不读事件流（C 类命中无需读回 payload）。``ReplayContexts`` 聚合层
    保证三组件拿到的是同一份 state / run_id / mode。
    """
    run_id: str
    state: ExecutionState
    mode: str = RESUME
    impl_fp: str = DEFAULT_STATE_IMPL_FP

    def __post_init__(self) -> None:
        if not self.run_id:
            raise StateWriteReplayError("run_id 不能为空（per-run 隔离 Q56）")
        if self.mode not in (RESUME, READ_ONLY):
            raise StateWriteReplayError(f"非法 replay mode: {self.mode!r}")
        if self.state.run_id != self.run_id:
            raise StateWriteReplayError(
                f"state.run_id={self.state.run_id!r} 与 ctx.run_id="
                f"{self.run_id!r} 不一致（跨 run 污染）")


def compute_state_write_effect_key(
    ctx: StateWriteReplayContext,
    *,
    op: str,
    scope: Mapping[str, Any],
    params: Mapping[str, Any],
) -> str:
    """计算 C 类状态写 Effect 键（首跑执行前可算，恢复同源重算命中）。

    ``scope`` 只允许 SCOPE_KEYS 白名单标量（通常只 run_id）；fid/session_id 等
    非白名单身份放 ``params``。``params`` 只放稳定身份——reason/started_at 等
    纯描述噪音由 ``compute_effect_key`` 的 NOISE_PARAM_KEYS 剔除，调用方不应
    把随时间变化的字段塞进来当身份。
    """
    if not op or not isinstance(op, str):
        raise StateWriteReplayError(f"op 必须是非空字符串，实际 {op!r}")
    scope_in = dict(scope or {})
    scope_in["run_id"] = ctx.run_id  # 强制同源，调用方无权覆盖
    # 剔除 C 类描述字段，只保留身份（fid / 目标状态 / layer / role / round_idx）。
    params_in = {
        k: v for k, v in (params or {}).items()
        if k not in STATE_PARAM_NOISE
    }
    return compute_effect_key(
        kind="STATE_WRITE",
        op=op,
        scope=scope_in,
        params=params_in,
        impl_fp=ctx.impl_fp,
        provider_fp="",  # 确定性状态写，无 provider 维度
    )


@dataclass(frozen=True)
class StateWriteReplayDecision:
    """一次 C 类状态写的判定结果。

    ``hit=True`` 时调用方跳过写口副作用；``event_ref`` 取自投影里 primary
    事件的内容哈希，供 RESUME 写 EFFECT_REPLAYED 的 result_ref 留痕。
    """
    hit: bool
    reason: str
    record: Optional[EffectRecord] = None
    event_ref: str = ""


def resolve_state_write_replay(
    ctx: StateWriteReplayContext,
    effect_key: str,
) -> StateWriteReplayDecision:
    """同源判定：投影命中即返回（C 类无读回值），纯函数、零 append、零 event_log 依赖。

    Effect 自描述 fp 就是 effect_key 本身（键已含全部身份参数）；篡改 fp
    会先被 ``ExecutionState.from_events`` 的指纹守卫拒掉。
    """
    record = ctx.state.lookup(effect_key, effect_key)
    if record is None:
        return StateWriteReplayDecision(hit=False, reason="no_effect")
    return StateWriteReplayDecision(
        hit=True, reason="hit", record=record,
        event_ref=record.event_ref,
    )


@dataclass(frozen=True)
class StateWriteEffectMeta:
    """首跑执行写口时原子并入事件 append 的 Effect 元数据 + scope。

    与 TrialEffectMeta 同构：``fp`` 就是 effect_key（自描述）；``scope`` 显式
    持 run_id（Q56 per-run 隔离）。调用方须把 ``to_payload()`` 并入**写口那
    一次** append（拆成"先写状态、后补 Effect"会留崩溃窗口 → 恢复重复写）。
    """
    run_id: str
    effect_key: str
    op: str

    @property
    def fp(self) -> str:
        return self.effect_key

    @property
    def scope(self) -> Dict[str, str]:
        return {"run_id": self.run_id}

    def to_payload(self) -> Dict[str, Any]:
        return build_effect_payload(
            self.effect_key, kind="STATE_WRITE", op=self.op, fp=self.fp,
        )


def replay_marker_payload(
    decision: StateWriteReplayDecision,
    effect_key: str,
    op: str,
) -> Dict[str, Any]:
    """RESUME 命中时构造 EFFECT_REPLAYED 的 ``_effect`` 元数据。

    READ_ONLY 模式调用方不得调用本函数（零 append 纪律）。
    """
    if not decision.hit or decision.record is None:
        raise StateWriteReplayError("replay marker 仅在命中时构造")
    return build_effect_payload(
        effect_key, kind="STATE_WRITE", op=op, fp=effect_key,
        result_ref=decision.event_ref, replayed=True,
    )


def begin_state_write(
    ctx: Optional[StateWriteReplayContext],
    event_log: Any,
    *,
    op: str,
    scope: Mapping[str, Any],
    params: Mapping[str, Any],
) -> "StateWriteGate":
    """状态写口的统一前置判定（三组件共用，避免判定样板分叉）。

    返回 ``StateWriteGate``，调用方按 ``gate.action`` 处置：

    - ``replay``/``skip``：命中——跳过副作用（RESUME 由本函数写
      EFFECT_REPLAYED 留痕，READ_ONLY 零 append）；
    - ``execute``：未命中 RESUME——执行写口，把 ``gate.meta.to_payload()``
      原子并入写口那一次 append，scope 用 ``gate.meta.scope``；
    - 未命中 READ_ONLY 直接抛 ``StateWriteReplayStop``（零 append）。

    ctx=None（默认）时恒返回 ``execute`` 且 ``gate.meta=None``——零行为变更。
    """
    if ctx is None:
        return StateWriteGate(action="execute", decision=None,
                              effect_key="", meta=None)
    key = compute_state_write_effect_key(ctx, op=op, scope=scope,
                                         params=params)
    decision = resolve_state_write_replay(ctx, key)
    if decision.hit:
        if ctx.mode == RESUME:
            from quant_swarm.core.effect.event_meta import attach_effect
            from quant_swarm.core.events import EFFECT_REPLAYED
            event_log.append(
                EFFECT_REPLAYED,
                attach_effect(
                    {"op": op},
                    replay_marker_payload(decision, key, op),
                ),
                scope={"run_id": ctx.run_id},
            )
            return StateWriteGate(action="replay", decision=decision,
                                  effect_key=key, meta=None)
        # READ_ONLY 命中：静默跳过，零 append
        return StateWriteGate(action="skip", decision=decision,
                              effect_key=key, meta=None)
    if ctx.mode == READ_ONLY:
        raise StateWriteReplayStop(
            f"READ_ONLY 模式状态写 Effect 未命中: op={op} "
            f"scope={dict(scope)} params={dict(params)}（停止，零 append）")
    return StateWriteGate(
        action="execute", decision=decision, effect_key=key,
        meta=StateWriteEffectMeta(run_id=ctx.run_id, effect_key=key, op=op),
    )


@dataclass(frozen=True)
class StateWriteGate:
    """``begin_state_write`` 的判定结果；调用方据此决定是否执行副作用。"""
    action: str  # execute / replay / skip
    decision: Optional[StateWriteReplayDecision]
    effect_key: str
    meta: Optional[StateWriteEffectMeta]

    @property
    def should_execute(self) -> bool:
        return self.action == "execute"


__all__ = [
    "DEFAULT_STATE_IMPL_FP", "FSM_OP", "SKILL_OP", "MEMORY_OP",
    "STATE_WRITE_OPS", "StateWriteReplayError", "StateWriteReplayStop",
    "StateWriteReplayContext", "StateWriteReplayDecision",
    "StateWriteEffectMeta", "StateWriteGate",
    "compute_state_write_effect_key", "resolve_state_write_replay",
    "replay_marker_payload", "begin_state_write",
    "READ_ONLY", "RESUME",
]

"""C 类 N 计数 Effect 拦截（Q72/Q73 设计稿 §3.4，第 3 步）。

**落点纪律**：`record_trial` 四处调用（orchestrator 步骤 4/5/6 + narrator）
全部经 ``GovernanceLayer.record_trial`` 门面且不使用返回值，故拦截放在门面层。
**不改 `TrialCounter` / `SearchBatchCounter` 的 N 语义**——不给它们加 hid 去重
（同 hid 不同阶段是合法的多条试验）；幂等是"重放时压根不调记账"，而不是让
记账自己判断见过没有。

**原子性**：`_effect` 元数据并入 ``TRIAL_RECORDED`` 那一次 append（经
``SearchBatchCounter.record(effect_meta=...)`` 透传）。若拆成"先记账、后补 Effect
事件"，中间崩溃会让恢复重记一次、直接污染 FDR 分母。命中读回**直接从
TRIAL_RECORDED 事件的 payload 重建 TrialRecord**，不引入快照/第二真相源。

**内容寻址键**：scope={run_id, batch_id, hid}；params={screening_level,
narrative_hash, policy_hash, mode}（mode 进键——exploratory 与 production
的 N 口径不同，不能互相命中）；impl_fp 默认 ``trial_record_v1``；provider_fp
留空（N 记账是确定性角色）。`net_sharpe`/`n_obs` 是结果值不是身份，不进键。

**双模式同源**：RESUME/READ_ONLY 共用 ``resolve_trial_replay``；命中读回不记账，
未命中 RESUME 记账 + 落 `_effect`，READ_ONLY 停止 + 零 append。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

from quant_swarm.core import events as flow_events
from quant_swarm.core.effect.event_meta import read_effect
from quant_swarm.core.effect.key import compute_effect_key
from quant_swarm.core.effect.llm_replay import READ_ONLY, RESUME
from quant_swarm.core.effect.state import EffectRecord, ExecutionState
from quant_swarm.core.stats.trial_counter import ScreeningLevel, TrialRecord

TRIAL_OP = "gov.record_trial"
DEFAULT_TRIAL_IMPL_FP = "trial_record_v1"


class TrialReplayError(RuntimeError):
    """N 计数 Effect 判定失败（跨 run / 元数据缺失 / 事件分叉）。"""


class TrialReplayStop(TrialReplayError):
    """READ_ONLY 模式 N Effect 未命中：停止，绝不记账（零 append）。"""


@dataclass
class TrialReplayContext:
    """挂在 ``GovernanceLayer`` 上的可选 N 拦截上下文；默认 None = 零行为变更。

    ``state`` 由调用方从事件流 ``ExecutionState.from_events(...)`` 构造后注入，
    本模块不自己读事件流（保持与事实源的单向依赖）；``event_log`` 只用于命中后
    读回原 ``TrialRecord``（只读查询，不 append）。
    """
    run_id: str
    state: ExecutionState
    event_log: Any
    mode: str = RESUME
    impl_fp: str = DEFAULT_TRIAL_IMPL_FP

    def __post_init__(self) -> None:
        if not self.run_id:
            raise TrialReplayError("run_id 不能为空（per-run 隔离 Q56）")
        if self.mode not in (RESUME, READ_ONLY):
            raise TrialReplayError(f"非法 replay mode: {self.mode!r}")
        if self.state.run_id != self.run_id:
            raise TrialReplayError(
                f"state.run_id={self.state.run_id!r} 与 ctx.run_id="
                f"{self.run_id!r} 不一致（跨 run 污染）")


def compute_trial_effect_key(
    ctx: TrialReplayContext,
    *,
    batch_id: str,
    hid: str,
    screening_level: Any,
    narrative_hash: str,
    policy_hash: str,
    mode: str,
) -> str:
    """计算 N 计数 Effect 键（与首次记账同源，resume 可重算命中）。"""
    level = getattr(screening_level, "value", str(screening_level))
    return compute_effect_key(
        kind="STATE_WRITE",
        op=TRIAL_OP,
        scope={"run_id": ctx.run_id, "batch_id": batch_id, "hid": hid},
        params={
            "screening_level": level,
            "narrative_hash": narrative_hash,
            "policy_hash": policy_hash,
            # mode 进键：exploratory/production 的 N 口径不同，严禁互命中。
            "mode": getattr(mode, "value", str(mode)),
        },
        impl_fp=ctx.impl_fp,
        provider_fp="",  # N 记账是确定性角色，无 provider 维度
    )


@dataclass(frozen=True)
class TrialReplayDecision:
    """一次 N Effect 的读回判定。

    hit=True 时 ``trial_record`` 是从原 TRIAL_RECORDED 事件 payload 重建的
    TrialRecord，``event_ref`` 是该事件的 content_hash；调用方据此跳过记账。
    """
    hit: bool
    reason: str
    record: Optional[EffectRecord] = None
    trial_record: Optional[TrialRecord] = None
    event_ref: str = ""


def resolve_trial_replay(
    ctx: TrialReplayContext,
    effect_key: str,
) -> TrialReplayDecision:
    """同源判定：投影命中 → 从事件 payload 读回 TrialRecord。纯函数，零 append。

    Effect 自描述 fp 就是 effect_key 本身（键已含全部身份参数）；篡改 fp 会
    先被 ``ExecutionState.from_events`` 的指纹守卫拒掉。
    """
    record = ctx.state.lookup(effect_key, effect_key)
    if record is None:
        return TrialReplayDecision(hit=False, reason="no_effect")
    events: List[Any] = ctx.event_log.query(flow_events.TRIAL_RECORDED)
    for event in events:
        meta = read_effect(event.payload)
        if not meta or meta.get("effect_key") != effect_key:
            continue
        # 剔除事件保留键：_effect 是本 Effect 元数据、_scope 是 append 注入的
        # 作用域（run_id/q56），二者都不是 TrialRecord 字段。
        payload = {
            k: v for k, v in event.payload.items()
            if k not in ("_effect", "_scope")
        }
        try:
            trial_record = TrialRecord(**payload)
        except TypeError as e:
            return TrialReplayDecision(
                hit=False,
                reason=f"trial_record_rebuild_failed: {type(e).__name__}",
                record=record, event_ref=event.content_hash,
            )
        return TrialReplayDecision(
            hit=True, reason="hit", record=record,
            trial_record=trial_record, event_ref=event.content_hash,
        )
    # Effect 投影有记录但事件读不回 → 不静默放行，按未命中重做并留痕。
    return TrialReplayDecision(
        hit=False, reason="trial_record_missing", record=record)


@dataclass(frozen=True)
class TrialEffectMeta:
    """首次记账时透传给 ``SearchBatchCounter.record`` 的 Effect 元数据 + scope。

    scope 显式持有 run_id（Q56 per-run 隔离），由调用方从 ``ctx.run_id`` 注入；
    fp 就是 effect_key（键已含全部身份参数，自描述）。
    """
    run_id: str
    effect_key: str

    @property
    def fp(self) -> str:
        return self.effect_key

    @property
    def scope(self) -> Dict[str, str]:
        return {"run_id": self.run_id}

    def to_payload(self) -> Dict[str, Any]:
        from quant_swarm.core.effect.event_meta import build_effect_payload
        return build_effect_payload(
            self.effect_key, kind="STATE_WRITE", op=TRIAL_OP, fp=self.fp,
        )


__all__ = [
    "TRIAL_OP", "DEFAULT_TRIAL_IMPL_FP", "TrialReplayError", "TrialReplayStop",
    "TrialReplayContext", "TrialReplayDecision", "TrialEffectMeta",
    "compute_trial_effect_key", "resolve_trial_replay",
]

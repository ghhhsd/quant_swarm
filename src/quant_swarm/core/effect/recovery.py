"""ReplayContexts：一次 fold 装配三处 Effect 读回上下文（Q84 恢复入口）。

**为什么需要聚合层**：Q80/Q81/Q83 已在组件层各加了一个可选 ``replay_context``
（AuditedLLMClient / GovernanceLayer / ToolExecutor），但它们各自要求调用方
先构造 ``ExecutionState.from_events(...)`` 再传入。链 B 的恢复入口若逐处手工
fold、逐处传参，极易出现三处用了不同 state / 不同 mode / 不同 run_id 的分叉——
那会让"双模式同源"退化成"三份真相"。本模块把这件事收敛成一次 fold：

    replay = ReplayContexts.from_event_log(event_log, run_id, mode=RESUME)
    llm   = build_llm(..., replay_context=replay.llm_context)
    gov   = GovernanceLayer(..., replay_context=replay.trial_context)
    orch  = Orchestrator(..., governance=gov, replay_contexts=replay)

三处 context 共享同一个 ``ExecutionState``（同一 run_id 的 append-only fold），
同一个 mode、同一个 event_log 句柄。任何一处想自己去读事件流都做不到——
state 由工厂构造后只读，context 工厂方法只做包装。

**零行为变更纪律**：本模块是纯装配，不做 append、不读快照正文、不改事件流。
入口未构造 ReplayContexts 时三处组件仍拿到 None，行为与 Q83 之前完全一致。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from quant_swarm.core.effect.llm_replay import (
    DEFAULT_IMPL_FP, READ_ONLY, RESUME, LLMReplayContext,
)
from quant_swarm.core.effect.tool_replay import ToolReplayContext
from quant_swarm.core.effect.trial_replay import (
    DEFAULT_TRIAL_IMPL_FP, TrialReplayContext,
)
from quant_swarm.core.effect.state import ExecutionState

REPLAY_MODES = (RESUME, READ_ONLY)


class ReplayContextError(RuntimeError):
    """恢复入口装配失败（非法 mode / run_id / 事件流句柄缺位）。"""


@dataclass(frozen=True)
class ReplayContexts:
    """三处 Effect 读回上下文的聚合；一次 fold，共享同一 state。

    ``event_log`` 只用于两处需要"命中后读回原事件 payload"的 context
    （Trial 读回 TrialRecord、Tool 读回固化 output）；LLM 的读回走
    ``SnapshotStore``，不需要 event_log。聚合层不持有快照 store——它由
    LLM client 自己构造，避免两处真相。
    """

    run_id: str
    state: ExecutionState
    mode: str
    event_log: Any = None

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ReplayContextError("run_id 不能为空（per-run 隔离 Q56）")
        if self.mode not in REPLAY_MODES:
            raise ReplayContextError(
                f"非法 replay mode: {self.mode!r}，只允许 {REPLAY_MODES}")
        if self.state.run_id != self.run_id:
            raise ReplayContextError(
                f"state.run_id={self.state.run_id!r} 与 run_id="
                f"{self.run_id!r} 不一致（跨 run 污染）")

    @classmethod
    def from_events(cls, events: List[Any], run_id: str, event_log: Any,
                    *, mode: str = RESUME,
                    strict: bool = True) -> "ReplayContexts":
        """从事件列表一次 fold 出 state，装配三处 context（零 append）。

        ``strict`` 透传 ``ExecutionState.from_events``：带 ``_effect`` 但无
        run_id scope 的事件默认显式拒绝，不进投影。
        """
        if mode not in REPLAY_MODES:
            raise ReplayContextError(
                f"非法 replay mode: {mode!r}，只允许 {REPLAY_MODES}")
        state = ExecutionState.from_events(events, run_id, strict=strict)
        return cls(run_id=run_id, state=state, mode=mode,
                   event_log=event_log)

    @classmethod
    def from_event_log(cls, event_log: Any, run_id: str, *,
                       mode: str = RESUME,
                       strict: bool = True) -> "ReplayContexts":
        """从事件流句柄装配（工厂读全量事件；EventLog 有 get_events/query）。"""
        events = event_log.get_events() if hasattr(event_log, "get_events") \
            else event_log.query(scope={"run_id": run_id})
        return cls.from_events(events, run_id, event_log, mode=mode,
                               strict=strict)

    # ---- 三处 context 工厂：共享 self.state / self.mode / self.run_id ----
    @property
    def llm_context(self) -> LLMReplayContext:
        return LLMReplayContext(
            run_id=self.run_id, state=self.state, mode=self.mode,
            impl_fp=DEFAULT_IMPL_FP)

    @property
    def trial_context(self) -> TrialReplayContext:
        return TrialReplayContext(
            run_id=self.run_id, state=self.state,
            event_log=self.event_log, mode=self.mode,
            impl_fp=DEFAULT_TRIAL_IMPL_FP)

    @property
    def tool_context(self) -> ToolReplayContext:
        return ToolReplayContext(
            run_id=self.run_id, state=self.state,
            event_log=self.event_log, mode=self.mode)

    @property
    def state_write_context(self):
        """Q85 C 类（FSM/skill/记忆）共享的 StateWriteReplayContext。

        三组件（FactorLifecycleManager/SkillStore/SessionManager）共用同一份，
        与 llm/trial/tool 同源 fold、同 run_id/mode。延迟 import 避循环。
        """
        from quant_swarm.core.effect.state_replay import (
            StateWriteReplayContext,
        )
        return StateWriteReplayContext(
            run_id=self.run_id, state=self.state, mode=self.mode)

    # ---- 可观测 ----
    def to_dict(self) -> Dict[str, Any]:
        effects = self.state.to_dict()["effects"]
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "effect_count": len(effects),
            "kinds": sorted({v.get("kind", "") for v in effects.values()}),
            "cursor": self.state.cursor,
            "completed_steps": list(self.state.completed_steps),
            "compensation_stack": list(self.state.compensation_stack),
        }


__all__ = [
    "REPLAY_MODES", "ReplayContextError", "ReplayContexts",
]

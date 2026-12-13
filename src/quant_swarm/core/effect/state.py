"""ExecutionState：从事件流 fold 出的执行投影（Q73 设计稿 §4）。

**真相源纪律**：本类是 append-only 事件流的**只读投影**，不是独立 state 表、
不是判定源；任何时候都可以丢弃并从事件重建。checkpoint 只加速这个 fold
（Q70 分层），对账失败即退化全量 fold。

**per-run 隔离**：只 fold ``event.scope["run_id"] == run_id`` 的事件（Q56）。
带 ``_effect`` 但缺 run_id 的事件默认显式拒绝（strict=True），避免跨 run 污染。

**补偿栈**：恢复后 ``SagaExecutor.completed`` 为空，失败时无人补偿（Q78 补充）——
故从 ``SAGA_STEP_COMPLETED``/``SAGA_STEP_COMPENSATED`` 事件重建"已完成且需补偿"
的步栈，供恢复路径使用。步级 progress 只做摘要（Q55），不参与 Effect 命中判定。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

from quant_swarm.core import events as flow_events
from quant_swarm.core.effect.event_meta import read_effect


class EffectProjectionError(RuntimeError):
    """Effect 投影对账失败（跨 run / 缺 scope / 指纹冲突）。"""


class DuplicateEffectError(EffectProjectionError):
    """同一 (run_id, effect_key) 被两次写入（Q77 拍板：硬失败，不软拒）。"""


class EffectFingerprintMismatch(EffectProjectionError):
    """同键 Effect 的 fp 不一致——内容寻址键与结果分叉。"""


@dataclass(frozen=True)
class EffectRecord:
    """单个 Effect 的投影记录。"""
    key: str
    kind: str
    op: str
    fp: str
    event_ref: str          # 首次执行事件的 content_hash
    result_ref: str = ""    # .snapshots/*.json 路径或结果引用
    replay_count: int = 0   # 命中读回次数（不重复计费）

    @property
    def status(self) -> str:
        return "executed" if self.event_ref else "replayed_only"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key, "kind": self.kind, "op": self.op, "fp": self.fp,
            "event_ref": self.event_ref, "result_ref": self.result_ref,
            "replay_count": self.replay_count, "status": self.status,
        }


@dataclass
class ExecutionState:
    """一次 run 的执行投影（线性步序 + Effect 表 + 补偿栈）。"""
    run_id: str
    effects: Dict[str, EffectRecord] = field(default_factory=dict)
    progress: Dict[str, str] = field(default_factory=dict)
    completed_steps: List[str] = field(default_factory=list)
    compensation_stack: List[str] = field(default_factory=list)
    cursor: str = ""            # 最后完成的步骤名；"" 表示尚未开始

    def lookup(self, key: str, fp: str) -> Optional[EffectRecord]:
        """命中判定：键存在且 fp 一致才命中；fp 不符按未命中处理（重做）。"""
        rec = self.effects.get(key)
        if rec is None or rec.fp != fp:
            return None
        return rec

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "effects": {k: v.to_dict() for k, v in self.effects.items()},
            "progress": dict(self.progress),
            "completed_steps": list(self.completed_steps),
            "compensation_stack": list(self.compensation_stack),
            "cursor": self.cursor,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "ExecutionState":
        effects: Dict[str, EffectRecord] = {}
        for key, raw in (d.get("effects") or {}).items():
            effects[key] = EffectRecord(
                key=key, kind=raw["kind"], op=raw["op"], fp=raw["fp"],
                event_ref=raw.get("event_ref", ""),
                result_ref=raw.get("result_ref", ""),
                replay_count=int(raw.get("replay_count", 0)),
            )
        return cls(
            run_id=d["run_id"], effects=effects,
            progress=dict(d.get("progress") or {}),
            completed_steps=list(d.get("completed_steps") or []),
            compensation_stack=list(d.get("compensation_stack") or []),
            cursor=str(d.get("cursor") or ""),
        )

    @classmethod
    def from_events(cls, events: List[Any], run_id: str,
                    *, strict: bool = True) -> "ExecutionState":
        """从事件流 fold 出执行投影（纯函数，零 append）。

        strict=True（默认）时，带 ``_effect`` 但无 run_id scope 的事件显式拒绝；
        strict=False 时跳过这些事件（历史无 scope 事件的只读兼容路径）。
        """
        if not run_id:
            raise EffectProjectionError("run_id 不能为空（per-run 隔离）")
        state = cls(run_id=run_id)
        seen_primary: Dict[str, str] = {}

        for event in events:
            scope = event.scope if hasattr(event, "scope") else {}
            has_effect = bool(read_effect(event.payload))
            event_run = scope.get("run_id")
            if event_run != run_id:
                # 明确属于别的 run → 静默跳过（per-run 隔离，不污染本 run）。
                # 完全没有 run_id 的 Effect 事件则是 scope 缺口 → strict 拒绝。
                if has_effect and event_run is None and strict:
                    raise EffectProjectionError(
                        f"Effect 事件 {event.event_type} 无 run_id scope"
                        f"（scope={scope}）；无 scope 的 Effect 不得进投影")
                continue

            meta = read_effect(event.payload)
            if meta:
                cls._fold_effect(state, event, meta, seen_primary)
            cls._fold_step(state, event)

        return state

    @staticmethod
    def _fold_effect(state: "ExecutionState", event: Any,
                     meta: Dict[str, Any], seen_primary: Dict[str, str]) -> None:
        key = meta.get("effect_key")
        fp = meta.get("fp")
        if not key or fp is None:
            raise EffectProjectionError(
                f"Effect 事件 {event.event_type} 元数据缺 effect_key/fp")
        replayed = bool(meta.get("replayed"))
        existing = state.effects.get(key)

        if existing is not None and existing.fp != fp:
            raise EffectFingerprintMismatch(
                f"Effect {key} 的 fp 冲突: {existing.fp} vs {fp}")

        if replayed:
            rec = existing or EffectRecord(
                key=key, kind=meta.get("kind", ""), op=meta.get("op", ""),
                fp=fp, event_ref="", result_ref=meta.get("result_ref", ""),
            )
            state.effects[key] = EffectRecord(
                key=rec.key, kind=rec.kind, op=rec.op, fp=rec.fp,
                event_ref=rec.event_ref, result_ref=rec.result_ref,
                replay_count=rec.replay_count + 1,
            )
            return

        if key in seen_primary:
            raise DuplicateEffectError(
                f"同一 (run_id, effect_key) 重复写入: {key}；"
                f"原事件 {seen_primary[key]}，现事件 {event.content_hash}")
        seen_primary[key] = event.content_hash
        state.effects[key] = EffectRecord(
            key=key, kind=meta.get("kind", ""), op=meta.get("op", ""),
            fp=fp, event_ref=event.content_hash,
            result_ref=meta.get("result_ref", ""),
            replay_count=existing.replay_count if existing else 0,
        )

    @staticmethod
    def _fold_step(state: "ExecutionState", event: Any) -> None:
        step = event.payload.get("step")
        if not step:
            return
        t = event.event_type
        if t == flow_events.SAGA_STEP_COMPLETED:
            state.progress[step] = "completed"
            if step not in state.completed_steps:
                state.completed_steps.append(step)
                state.compensation_stack.append(step)
            state.cursor = step
        elif t == flow_events.SAGA_STEP_SKIPPED:
            state.progress[step] = "skipped"
            state.cursor = step
        elif t == flow_events.SAGA_STEP_FAILED:
            state.progress[step] = "failed"
        elif t == flow_events.SAGA_STEP_COMPENSATED:
            state.progress[step] = "compensated"
            if step in state.compensation_stack:
                state.compensation_stack.remove(step)


__all__ = [
    "EffectProjectionError", "DuplicateEffectError", "EffectFingerprintMismatch",
    "EffectRecord", "ExecutionState",
]

"""ExecutionState 投影（v6.26）：effect 级执行状态的唯一内存视图。

设计纪律（与 checkpoint.py 一致）：
- 真相源永远是 append-only 事件流；本对象是**从事件流 fold 出来的投影**，
  从不作为真相源，也不会被持久化成"另一个状态库"。
- checkpoint 只是加速这个 fold 的可丢弃结构：对账失败就退化成全量 rebuild，
  绝不带着不匹配的状态继续运行。
- 只读重建（read-only）与断点续跑（resume）共用同一个 fold 结果，唯一区别
  是"未命中 effect 时怎么办"——只读停下并标记未发生，续跑执行并落事件。
  （Q59 白板 / Q61 统一模型）

本对象遵循 checkpoint.Projection 协议（export_state/restore_state/apply_event），
因此可以塞进现有 Checkpoint 的 projections 字典，直接复用 verify + replay_from。

四类加载的状态：
1. identity：run_id / mode / window / fused 指纹 / 过滤口径（来自 RESEARCH_MODE_ENTERED）
2. effects：step_key -> {output_fp, result, step_name}（来自 EXEC_STEP_SNAPSHOT）
3. cursor：当前执行游标（最后一个完成的 step_key）
4. progress：每步 JSON 摘要（供只读重建直接展示）
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from quant_swarm.core import events as ev

EXECUTION_STATE_NAME = "execution"
EXECUTION_STATE_VERSION = 1


def canonical_fp(payload: Any) -> str:
    """对 JSON 可序列化结果算稳定指纹（output_fp / step 命中校验）。"""
    try:
        text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError) as e:
        raise TypeError(f"effect 结果必须 JSON 可序列化: {e}") from e
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def step_key(entry: str, step_name: str, inputs: Dict[str, Any]) -> str:
    """effect 内容寻址键：入口 + 步名 + 稳定输入指纹。

    键由"这一步是什么"决定，而非"跑到第几步"（Q59 白板原则）。
    impl_version 由调用方并入 inputs，实现变更即键变更，不复用旧结果。
    """
    body = {"entry": entry, "step": step_name,
            "inputs": inputs}
    return canonical_fp(body)


@dataclass
class ExecutionState:
    """从事件流 fold 出的执行状态投影（不可作为真相源）。"""
    version: int = EXECUTION_STATE_VERSION
    run_id: str = ""
    identity: Dict[str, Any] = field(default_factory=dict)
    effects: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    cursor: str = ""
    progress: Dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Projection 协议（可直接进 Checkpoint.projections）
    # ------------------------------------------------------------------
    def export_state(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "run_id": self.run_id,
            "identity": dict(self.identity),
            "effects": {k: dict(v) for k, v in self.effects.items()},
            "cursor": self.cursor,
            "progress": dict(self.progress),
        }

    def restore_state(self, state: Dict[str, Any]) -> None:
        if int(state.get("version", 0)) != EXECUTION_STATE_VERSION:
            raise ValueError(
                f"ExecutionState 版本不符: {state.get('version')} "
                f"!= {EXECUTION_STATE_VERSION}")
        self.version = int(state["version"])
        self.run_id = str(state.get("run_id", ""))
        self.identity = dict(state.get("identity") or {})
        self.effects = {k: dict(v) for k, v in (state.get("effects") or {}).items()}
        self.cursor = str(state.get("cursor", ""))
        self.progress = dict(state.get("progress") or {})

    def apply_event(self, event) -> None:
        """增量 fold 单个事件（只读，不产生任何副作用）。"""
        etype = event.event_type
        payload = event.payload
        scope = event.scope
        if etype == ev.EXEC_STEP_SNAPSHOT:
            if self.run_id and scope.get("run_id") not in ("", self.run_id):
                return  # 跨 run 隔离
            key = str(payload["step_key"])
            step_name = str(payload.get("step", payload.get("step_name", "")))
            self.effects[key] = {
                "step_name": step_name,
                "output_fp": str(payload["output_fp"]),
                "result": payload.get("result"),
            }
            self.cursor = key
            self.progress[step_name or key] = payload.get("result")
        elif etype == ev.RESEARCH_MODE_ENTERED:
            if self.run_id and scope.get("run_id") not in ("", self.run_id):
                return
            for k in ("run_id", "mode", "window", "fused_fingerprint",
                      "drop_st", "universe", "artifact_id"):
                if k in payload:
                    self.identity[k] = payload[k]

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def has(self, key: str) -> bool:
        return key in self.effects

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        rec = self.effects.get(key)
        return dict(rec) if rec else None

    def verify_result(self, key: str, result: Any) -> None:
        """读回结果指纹不符即拒绝（不静默接受脏结果）。"""
        rec = self.effects.get(key)
        if rec is None:
            raise KeyError(f"未找到 effect 快照: {key}")
        actual = canonical_fp(rec["result"])
        if actual != rec["output_fp"]:
            raise ValueError(
                f"effect 快照 output_fp 校验失败: {key} "
                f"记录 {rec['output_fp']}，实际 {actual}")

    @classmethod
    def from_events(cls, events: List[Any], *, run_id: str = "") -> "ExecutionState":
        """全量 fold（只读）；run_id 给定时只吸收该 run 的事件。"""
        state = cls(run_id=run_id)
        for event in events:
            state.apply_event(event)
        return state


__all__ = [
    "ExecutionState", "EXECUTION_STATE_NAME", "EXECUTION_STATE_VERSION",
    "canonical_fp", "step_key",
]

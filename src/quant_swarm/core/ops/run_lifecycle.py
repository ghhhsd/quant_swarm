"""run 级生命周期与恢复点（G1 白纸决策）。

G1 白纸决策原文：*「长任务的中断恢复点（run 级，而非仅事件流级
checkpoint）」*。本模块补这个缺口。

现状分界（务必区分，两者职责不同、不是重复造轮子）：

- **投影级 checkpoint**（``core/event_log/checkpoint.py``）：绑定
  ``last_seq`` / ``last_hash``，恢复的是**内存投影**（FactorMemory /
  SessionManager 等从事件流 rebuild 的加速快照）。它回答「投影状态
  能不能少回放几条事件」。

- **run 级恢复点**（本模块）：记录一次长任务（L7 夜间评分 / 每日增量 /
  季度反思）**执行到哪个阶段**，落事件流，恢复时判断「哪些阶段已完成、
  中断在哪个阶段」，支持从断点续跑而非从头重跑。它回答「任务跑到一半
  崩了，重启后从哪继续」。

红线（对齐 v2 §4.2「图框架不是真相源」）：

- run 级恢复点是**事件**（``RUN_PHASE_STARTED`` / ``RUN_PHASE_COMPLETED``），
  不是独立文件；真相源唯一是 append-only 事件流。任何 run 状态都能从
  事件流重建，本类只做「阶段推进的合法化 + 恢复点的重建」。
- 阶段推进是显式的、有顺序的：跳过未完成阶段直接标记后续阶段被拒，
  防止「看起来跑完了、实际统计失效」的静默断点（对齐主设计 §0.4
  「编排层总断点」的教训）。
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Set

from quant_swarm.core import events as flow_events


class RunLifecycleError(RuntimeError):
    """run 生命周期的非法状态：未启动、非法跳阶段、已关闭、run_id 错配等。"""


class RunPhase(enum.Enum):
    """一次长任务的可枚举阶段（按执行顺序，index 单调）。

    顺序是设计约定：阶段 index 越小越靠前。``STAGES_ORDERED`` 是权威顺序，
    ``RunRecovery`` 据此判断「下一个未完成阶段」。
    """

    COLD_START = "cold_start"      # 冷启动：加载事实源/契约/路由表
    INGEST = "ingest"              # 数据接入：拉取/融合面板
    MINE = "mine"                  # 因子挖掘：候选生成
    GRADE = "grade"                # 夜间评分 / 评测
    REFLECT = "reflect"            # 季度反思 / 学习沉淀
    PROMOTE = "promote"            # 晋升转正

    @property
    def index(self) -> int:
        return STAGES_ORDERED.index(self)


STAGES_ORDERED: list[RunPhase] = [
    RunPhase.COLD_START,
    RunPhase.INGEST,
    RunPhase.MINE,
    RunPhase.GRADE,
    RunPhase.REFLECT,
    RunPhase.PROMOTE,
]

# 生产主链路的阶段子集（G1 与 run_full 接线，Q49 补批）：
# 组合根负责 COLD_START（面板就绪）/ INGEST（声明就绪），run_full 负责
# MINE（kernel）/ GRADE（shadow）/ PROMOTE（ablation）；REFLECT 是 L7
# 季度反思阶段，不属于一次 run_full，留给独立流程。
PRODUCTION_STAGES: list[RunPhase] = [
    RunPhase.COLD_START,
    RunPhase.INGEST,
    RunPhase.MINE,
    RunPhase.GRADE,
    RunPhase.PROMOTE,
]
FULL_RUN_STAGES: list[RunPhase] = [
    RunPhase.MINE,
    RunPhase.GRADE,
    RunPhase.PROMOTE,
]


@dataclass
class RecoveredRun:
    """从事件流重建的一次运行状态（RunRecovery.recover 的产出）。"""

    run_id: str
    completed_phases: Set[RunPhase] = field(default_factory=set)
    current_phase: Optional[RunPhase] = None
    progress: Dict[str, Any] = field(default_factory=dict)
    stages: list = field(default_factory=lambda: list(STAGES_ORDERED))
    _closed: bool = False

    @property
    def next_phase(self) -> Optional[RunPhase]:
        """下一个待执行阶段（所有阶段完成则为 None）。"""
        if self.current_phase is None:
            return self.stages[0]
        idx = self.stages.index(self.current_phase)
        nxt = idx + 1
        return self.stages[nxt] if nxt < len(self.stages) else None

    @property
    def resume_from(self) -> Optional[RunPhase]:
        """中断后应从哪个阶段续跑。

        = 第一个未完成阶段。若 current_phase 尚未完成（中断在阶段中途），
        则续跑当前阶段；否则续跑 next_phase。
        """
        if self.current_phase is None:
            return self.stages[0]
        if self.current_phase not in self.completed_phases:
            return self.current_phase
        return self.next_phase

    @property
    def is_complete(self) -> bool:
        """所有阶段是否已完成。"""
        return self.next_phase is None and (
            self.current_phase is not None
            and self.current_phase in self.completed_phases
        )


class RunCheckpoint:
    """run 级恢复点：把「阶段完成」落成事件流，支持从断点续跑。

    用法（一次长任务的生命周期）：

        cp = RunCheckpoint(event_log, run_id="nightly-20261212")
        cp.start(RunPhase.COLD_START)
        cp.mark_completed(RunPhase.COLD_START)
        cp.start(RunPhase.INGEST)
        cp.mark_completed(RunPhase.INGEST, progress={"assets": 30})
        # ... 崩了 ...
        rec = RunRecovery(event_log).recover("nightly-20261212")
        assert rec.resume_from is RunPhase.MINE  # 从断点续跑，非从头
    """

    def __init__(self, event_log: Any, run_id: str, *,
                 stages: Optional[list] = None):
        self.event_log = event_log
        self.run_id = run_id
        # stages：本次运行的阶段序列（默认全六阶段）。生产主链路传
        # PRODUCTION_STAGES / FULL_RUN_STAGES 子集， REFLECT 不混入一次 full run。
        self.stages = list(stages or STAGES_ORDERED)
        self._started = False
        self._current: Optional[RunPhase] = None
        self._closed = False

    @property
    def current_phase(self) -> Optional[RunPhase]:
        """当前待推进阶段（公开只读，供组合根打印恢复点）。"""
        return self._current

    @classmethod
    def resume(cls, event_log: Any, recovered: RecoveredRun, *,
               stages: Optional[list] = None) -> "RunCheckpoint":
        """从恢复点续跑（Q49 缺口 1）：从第一个未完成阶段继续，不重放已完成阶段。

        语义：
        - `recovered` 由 `RunRecovery(event_log, stages=...).recover(run_id)` 产出，
          复用同一 run_id（真相源是事件流，不新建 run 身份）；
        - 从 `recovered.resume_from` 起续跑；若全部完成则 `_current=None`，
          后续任何 mark_completed 都会被拒（无阶段可推进）；
        - **不写** `RUN_PHASE_STARTED` 事件——起点证据已在事件流中，重复写会
          产生两条 start 破坏"起点唯一"；已完成阶段也不重放。
        - 写一条 `RUN_PHASE_RESUMED` 事件留痕（run_id + from phase），供审计
          "这次是从断点续跑"而非从头。
        """
        stages = list(stages or recovered.stages or STAGES_ORDERED)
        cp = cls(event_log, recovered.run_id, stages=stages)
        cp._started = True
        cp._current = recovered.resume_from
        if cp._current is not None and cp._current not in stages:
            raise RunLifecycleError(
                f"恢复点阶段 {cp._current.value} 不在本次 stages 中："
                f"{[p.value for p in stages]}")
        event_log.append(
            flow_events.RUN_PHASE_RESUMED,
            {"from_phase": (cp._current.value if cp._current else "")},
            scope={"run_id": recovered.run_id},
        )
        return cp

    def start(self) -> None:
        """声明一次运行开始（从本次 stages 的首阶段起）。

        写 ``RUN_PHASE_STARTED`` 事件，作为 run 生命周期的起点证据。
        """
        if self._closed:
            raise RunLifecycleError(f"run {self.run_id} 已关闭，不能再 start")
        if self._started:
            raise RunLifecycleError(f"run {self.run_id} 已 start，重复 start 拒绝")
        self._started = True
        self._current = self.stages[0]
        self.event_log.append(
            flow_events.RUN_PHASE_STARTED,
            {"phase": self._current.value},
            scope={"run_id": self.run_id},
        )

    def mark_completed(
        self, phase: RunPhase, *, progress: Optional[Dict[str, Any]] = None
    ) -> None:
        """标记某阶段完成，写 ``RUN_PHASE_COMPLETED`` 事件（恢复点）。

        约束（防「看起来跑完」的静默断点）：
        - 必须已 start；
        - 阶段必须按序推进：只有「当前阶段」可被标记完成，跳过未完成阶段
          直接标记后续阶段被拒。
        """
        if self._closed:
            raise RunLifecycleError(f"run {self.run_id} 已关闭，不能再标记阶段")
        if not self._started:
            raise RunLifecycleError(
                f"run {self.run_id} 未 start，不能标记阶段 {phase.value} 完成")
        if self._current is None:
            raise RunLifecycleError(f"run {self.run_id} 无当前阶段")
        if phase is not self._current:
            raise RunLifecycleError(
                f"run {self.run_id} 阶段乱序：当前 {self._current.value}，"
                f"却标记 {phase.value} 完成（跳过阶段不被允许）")
        payload: Dict[str, Any] = {"phase": phase.value}
        if progress is not None:
            payload["progress"] = progress
        self.event_log.append(
            flow_events.RUN_PHASE_COMPLETED,
            payload,
            scope={"run_id": self.run_id},
        )
        # 推进到下一阶段（作为「当前阶段」，供下一轮 start/mark_completed）。
        idx = self.stages.index(phase)
        self._current = (
            self.stages[idx + 1] if idx + 1 < len(self.stages) else None
        )

    def close(self) -> None:
        """显式关闭 run（所有阶段完成或提前终止），此后拒绝任何阶段推进。"""
        if self._closed:
            raise RunLifecycleError(f"run {self.run_id} 已关闭")
        self._closed = True


class RunRecovery:
    """从事件流重建 run 状态，判断中断点。

    真相源唯一：只读事件流（``RUN_PHASE_STARTED`` / ``RUN_PHASE_COMPLETED``），
    不依赖任何内存缓存或独立文件。
    """

    def __init__(self, event_log: Any, *, stages: Optional[list] = None):
        self.event_log = event_log
        self.stages = list(stages or STAGES_ORDERED)

    def recover(self, run_id: str) -> RecoveredRun:
        """重建某 run 的完成状态，返回可续跑的恢复点。"""
        events = self.event_log.query(scope={"run_id": run_id})
        started = [e for e in events if e.event_type == flow_events.RUN_PHASE_STARTED]
        completed = [
            e for e in events if e.event_type == flow_events.RUN_PHASE_COMPLETED
        ]

        if not started and not completed:
            raise RunLifecycleError(
                f"run {run_id} 无任何阶段事件（未启动或 run_id 错配），拒绝恢复")

        done: Set[RunPhase] = set()
        progress: Dict[str, Any] = {}
        current: Optional[RunPhase] = None
        for e in completed:
            phase = RunPhase(e.payload["phase"])
            done.add(phase)
            if "progress" in e.payload:
                progress[phase.value] = e.payload["progress"]

        # 当前阶段 = 已完成阶段中在本次 stages 序列里 index 最大的那个
        # （阶段顺序推进；事件流里可能有别的流程的阶段，只认本次 stages）。
        in_scope: Set[RunPhase] = {p for p in done if p in self.stages}
        current = (max(in_scope, key=lambda p: self.stages.index(p))
                   if in_scope else None)

        closed = False
        # close 不落事件（本模块 close 是内存态），重建时以「是否全完成」判定。

        return RecoveredRun(
            run_id=run_id,
            completed_phases=in_scope,
            current_phase=current,
            progress=progress,
            stages=list(self.stages),
            _closed=closed,
        )


__all__ = [
    "RunLifecycleError",
    "RunPhase",
    "STAGES_ORDERED",
    "PRODUCTION_STAGES",
    "FULL_RUN_STAGES",
    "RecoveredRun",
    "RunCheckpoint",
    "RunRecovery",
]

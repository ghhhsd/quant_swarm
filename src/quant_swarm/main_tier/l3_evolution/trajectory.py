"""
轨迹记录器（v3.7 P0：借鉴 QuantaAlpha 的轨迹级进化）。

关键设计：
1. 把每个因子的完整生命周期（叙事哈希 → 辩论 → 编码 → DSL 检查 →
   回测 → 门控）存成一条轨迹。
2. 轨迹不是新存储——它是 event_log 的查询视图。
   给定 fid，按时间顺序拉出所有相关事件，构成轨迹。
3. 支持"定位失败步骤"：找到轨迹中第一个失败事件，
   供 L3 演化做定向重试（而非重新生成整个因子）。
4. 支持"轨迹段复用"：提取轨迹中的"高奖励段"（如辩论阶段很好），
   供 HypothesisPool 复用。

为什么需要：
- 当前 L3 只对 AST 节点做突变/交叉，不知道"因子为什么差"。
- 轨迹级进化能回答："假设阶段就错了" vs "编码阶段选错了函数"。
- 这直接对应 QuantaAlpha 的核心增量。

与 event_log 的关系：
- 轨迹记录器不写新事件，只读 event_log。
- 轨迹的"事件序列"就是 event_log 中该 fid 相关的所有事件。
"""
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any
from enum import Enum

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG


class TrajectoryStep(str, Enum):
    """轨迹步骤（按时间顺序）。"""
    NARRATIVE_COMMITTED = "narrative_committed"
    NARRATIVE_GATE_FAILED = "narrative_gate_failed"
    FAVOR_PASSED = "favor_passed"
    FACTOR_GATE_PASSED = "factor_gate_passed"
    FACTOR_GATE_FAILED = "factor_gate_failed"
    TRIAL_RECORDED = "trial_recorded"
    VAG_DECISION = "vag_decision"
    ELITE_ADMITTED = "elite_admitted"
    ELITE_EVICTED = "elite_evicted"
    TREE_NODE_ADDED = "tree_node_added"
    FAILURE_RECORDED = "failure_recorded"


# 步骤顺序（用于判断"轨迹走到哪一步失败"）
STEP_ORDER = {
    TrajectoryStep.NARRATIVE_COMMITTED: 0,
    TrajectoryStep.NARRATIVE_GATE_FAILED: 1,
    TrajectoryStep.FAVOR_PASSED: 2,
    TrajectoryStep.FACTOR_GATE_PASSED: 2,
    TrajectoryStep.FACTOR_GATE_FAILED: 2,
    TrajectoryStep.TRIAL_RECORDED: 3,
    TrajectoryStep.VAG_DECISION: 4,
    TrajectoryStep.TREE_NODE_ADDED: 5,
    TrajectoryStep.ELITE_ADMITTED: 6,
    TrajectoryStep.ELITE_EVICTED: 7,
    TrajectoryStep.FAILURE_RECORDED: 8,
}


@dataclass
class TrajectoryEvent:
    """轨迹中的单个事件。"""
    event_type: str
    timestamp: float
    payload: Dict[str, Any]
    content_hash: str


@dataclass
class Trajectory:
    """
    单个因子的完整轨迹。

    - fid：因子 ID
    - events：按时间顺序的事件列表
    - failed_step：第一个失败步骤（None 表示全成功）
    - failure_reason：失败原因
    - reward：轨迹的最终奖励（净 Sharpe；None 表示未完成）
    """
    fid: str
    events: List[TrajectoryEvent]
    failed_step: Optional[str] = None
    failure_reason: Optional[str] = None
    reward: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "fid": self.fid,
            "n_events": len(self.events),
            "failed_step": self.failed_step,
            "failure_reason": self.failure_reason,
            "reward": self.reward,
            "event_types": [e.event_type for e in self.events],
        }

    def get_step_events(self, step: TrajectoryStep) -> List[TrajectoryEvent]:
        """获取某一步骤的所有事件。"""
        return [e for e in self.events if e.event_type == step.value]


@dataclass
class TrajectorySegment:
    """
    轨迹段（用于经验复用）。

    - fid：源因子 ID
    - step：步骤类型
    - events：该步骤的事件
    - reward：该步骤的"奖励"（如辩论质量、编码通过率）
    """
    fid: str
    step: str
    events: List[TrajectoryEvent]
    reward: float


class TrajectoryRecorder:
    """
    轨迹记录器。

    用法：
        recorder = TrajectoryRecorder()
        trajectory = recorder.get_trajectory("h_001")
        if trajectory.failed_step:
            # 定位失败步骤，做定向重试
            failed_events = trajectory.get_step_events(...)
    """

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        # 反向索引：fid → 事件列表（懒构建）
        self._index: Optional[Dict[str, List[TrajectoryEvent]]] = None

    def _ensure_index(self) -> None:
        """构建 fid → 事件的索引（只构建一次）。"""
        if self._index is not None:
            return
        self._index = {}
        for event in self.event_log.events:
            fid = self._extract_fid(event)
            if fid is None:
                continue
            self._index.setdefault(fid, []).append(TrajectoryEvent(
                event_type=event.event_type,
                timestamp=event.timestamp,
                payload=event.payload,
                content_hash=event.content_hash,
            ))

    @staticmethod
    def _extract_fid(event) -> Optional[str]:
        """从事件中提取 fid。"""
        payload = event.payload
        # 不同事件类型的 fid 字段不同
        for key in ("hid", "fid", "layer"):
            if key in payload:
                val = payload[key]
                if isinstance(val, str):
                    return val
        return None

    def get_trajectory(self, fid: str) -> Trajectory:
        """
        获取单个因子的完整轨迹。

        按时间顺序拉出该 fid 的所有事件，构成轨迹。
        """
        self._ensure_index()
        events = list(self._index.get(fid, []))
        events.sort(key=lambda e: e.timestamp)

        trajectory = Trajectory(fid=fid, events=events)

        # 定位第一个失败步骤
        for ev in events:
            if ev.event_type in (
                    TrajectoryStep.NARRATIVE_GATE_FAILED.value,
                    TrajectoryStep.FACTOR_GATE_FAILED.value,
                    TrajectoryStep.FAILURE_RECORDED.value,
            ):
                trajectory.failed_step = ev.event_type
                # 失败原因
                trajectory.failure_reason = (
                        ev.payload.get("reason")
                        or ev.payload.get("message")
                        or ev.payload.get("trace", {}).get("message")
                )
                break

        # 提取奖励（净 Sharpe）
        for ev in events:
            if ev.event_type == TrajectoryStep.VAG_DECISION.value:
                stat = ev.payload.get("statistical", {})
                if stat and "mean_oos_sharpe" in stat:
                    trajectory.reward = float(stat["mean_oos_sharpe"])
                    break

        return trajectory

    def get_failed_trajectories(self,
                                step: Optional[str] = None
                                ) -> List[Trajectory]:
        """
        获取所有失败的轨迹。

        step：若指定，只返回"在该步骤失败"的轨迹。
        """
        self._ensure_index()
        failed = []
        for fid in self._index:
            traj = self.get_trajectory(fid)
            if traj.failed_step is None:
                continue
            if step is not None and traj.failed_step != step:
                continue
            failed.append(traj)
        return failed

    def get_successful_trajectories(self) -> List[Trajectory]:
        """获取所有成功的轨迹。"""
        self._ensure_index()
        successful = []
        for fid in self._index:
            traj = self.get_trajectory(fid)
            if traj.failed_step is None and traj.reward is not None:
                successful.append(traj)
        return successful

    def extract_segment(self, fid: str,
                        step: TrajectoryStep) -> Optional[TrajectorySegment]:
        """
        提取轨迹段（用于经验复用）。

        例如：提取某因子的"辩论阶段"段，若辩论质量很高，
        可供其他因子复用。
        """
        traj = self.get_trajectory(fid)
        step_events = traj.get_step_events(step)
        if not step_events:
            return None

        # 计算该步骤的"奖励"
        reward = self._compute_step_reward(step, step_events)
        return TrajectorySegment(
            fid=fid,
            step=step.value,
            events=step_events,
            reward=reward,
        )

    @staticmethod
    def _compute_step_reward(step: TrajectoryStep,
                             events: List[TrajectoryEvent]) -> float:
        """计算某步骤的奖励。"""
        if step == TrajectoryStep.VAG_DECISION:
            # 门控步骤：净 Sharpe 越高越好
            for ev in events:
                stat = ev.payload.get("statistical", {})
                if "mean_oos_sharpe" in stat:
                    return float(stat["mean_oos_sharpe"])
        elif step == TrajectoryStep.FAVOR_PASSED:
            # 叙事校验通过：奖励为 1
            return 1.0
        elif step == TrajectoryStep.FACTOR_GATE_PASSED:
            # 因子校验通过：奖励为 1
            return 1.0
        return 0.0

    def invalidate_index(self) -> None:
        """使索引失效（事件流新增后调用）。"""
        self._index = None
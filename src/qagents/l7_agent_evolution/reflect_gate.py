"""L7 reflect 独立触发门控（Q106 / Q111 P2）。

问题（Q105/Q106 取证）：`QuarterlyReflector.reflect` 现行门控是
`len(grades)<90 and round_idx%90!=0`——轮次取模 ≠ 样本量，且 wall-clock / 轮次
都不是真实触发源。项目 v6.14 已明确否决"按日历判断到期"（长假期失准），
改为**条数语义**：距上次 reflect 新增的 `skill_graded` 条数达门槛才触发。

设计（不动 Saga 12 步、不引入 wall-clock）：
- 新增 `L7_REFLECT_COMPLETED` 锚点事件，payload 记 `n_grades_seen`（当时
  skill_graded 总数）；
- 纯函数 `reflect_gate_decision()` 从事件流重建锚点，判 `n_now - n_seen >= N`；
- 执行 reflect 后写锚点。全部纯逻辑可测，event_log 通过参数注入。

`reflect` 本体与 Saga 调用保持不变（best-effort 链），本门控供独立命令使用。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

from qledger import events as flow_events

DEFAULT_N_GRADES_THRESHOLD = 90


@dataclass(frozen=True)
class ReflectGateDecision:
    """门控判定结果（供命令与测试断言）。"""
    should_reflect: bool
    n_grades_now: int
    n_grades_seen: int
    n_new: int
    threshold: int
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "should_reflect": self.should_reflect,
            "n_grades_now": self.n_grades_now,
            "n_grades_seen": self.n_grades_seen,
            "n_new": self.n_new,
            "threshold": self.threshold,
            "reason": self.reason,
        }


def _payload_of(ev) -> Mapping[str, Any]:
    if isinstance(ev, Mapping):
        return ev.get("payload", {}) or {}
    return getattr(ev, "payload", {}) or {}


def last_reflect_anchor(events: List) -> Optional[Mapping[str, Any]]:
    """从事件流取最近一次 reflect 锚点（无锚点返回 None）。按 append 顺序。"""
    anchor = None
    for ev in events:
        if getattr(ev, "event_type", None) == flow_events.L7_REFLECT_COMPLETED \
                or (isinstance(ev, Mapping)
                    and ev.get("event_type") == flow_events.L7_REFLECT_COMPLETED):
            anchor = _payload_of(ev)
    return anchor


def reflect_gate_decision(
    *,
    skill_graded_events: List,
    reflect_events: List,
    threshold: int = DEFAULT_N_GRADES_THRESHOLD,
) -> ReflectGateDecision:
    """条数门槛判定（纯函数）。

    - n_now = 当前 skill_graded 总数；
    - n_seen = 最近锚点的 n_grades_seen（无锚点 = 0）；
    - should_reflect = (n_now - n_seen) >= threshold。
    负向对照：轮次再大但新增条数不足 → False；无锚点首次恰达 N → True。
    """
    if threshold < 1:
        raise ValueError(f"threshold 必须 >= 1，实际 {threshold}")
    n_now = len(skill_graded_events)
    anchor = last_reflect_anchor(reflect_events)
    n_seen = int(anchor.get("n_grades_seen", 0)) if anchor else 0
    n_new = n_now - n_seen
    should = n_new >= threshold
    if anchor is None:
        reason = ("首次反思：累计评分已达门槛" if should
                  else f"首次反思：评分 {n_now} < 门槛 {threshold}")
    else:
        reason = (f"距上次反思新增 {n_new} >= {threshold}"
                  if should else f"距上次反思新增 {n_new} < {threshold}")
    return ReflectGateDecision(
        should_reflect=should, n_grades_now=n_now, n_grades_seen=n_seen,
        n_new=n_new, threshold=threshold, reason=reason,
    )


def record_reflect_completed(event_log, *, n_grades_seen: int,
                             run_id: str = "", n_proposals: int = 0) -> None:
    """执行 reflect 后写锚点事件（append-only，可 replay 重建门槛游标）。"""
    payload: Dict[str, Any] = {
        "n_grades_seen": int(n_grades_seen),
        "n_proposals": int(n_proposals),
    }
    if run_id:
        payload["run_id"] = str(run_id)
    scope = {"run_id": run_id} if run_id else None
    event_log.append(flow_events.L7_REFLECT_COMPLETED, payload, scope=scope)


__all__ = [
    "ReflectGateDecision", "DEFAULT_N_GRADES_THRESHOLD",
    "last_reflect_anchor", "reflect_gate_decision", "record_reflect_completed",
]

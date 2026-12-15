"""裁判血统（v6.9）：裁判阈值的版本 / 切段 / 审批。

补齐 provider 评审与「裁判不进化」纪律里点出的最后一环：

裁判（确定性阈值 FrozenThresholds）是系统正确性的唯一锚点——它不可进化，
但「不可进化」不等于「永远不变」。真正需要治理的是：**当人（研究员）显式
改变裁判标准时，必须像 provider 血统一样留痕、切段、审批**，否则：

1. 改了阈值，旧评分和新评分会被误判成同段可比（结论被污染）；
2. 改阈值没有审批号，事后无法回答"为什么这条分数标准变了、谁批的"；
3. ConfigVersionManager 虽然存在，但从未接入主链路（死代码 + 纸面纪律）。

本模块对齐 core.llm.model_lineage 的三件套，作用在裁判阈值上：

1. JudgeLineage：观测阈值内容哈希（FrozenThresholds.content_hash），变化即
   段号 +1、派生新 judge_anchor、写 `judge_config_changed` 事件。
2. judge_config_key / judge_segment_scores / assert_same_judge_segment：
   评分序列按裁判段切分，跨段比较硬拒绝。
3. audit_judge_change：阈值变更必须带 reason + approval_ref，否则视为
   「未审批的裁判变更」直接拒绝（对齐 audit_provider_switch）。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, TYPE_CHECKING

# qverdict 真相源不得顶层 import quant_swarm.core.*：core/__init__ 急切
# re-export judge_lineage 会回踩正在初始化的本模块（实测 ImportError，有据）。
# FrozenThresholds 仅作类型注解，且有 `from __future__ import annotations`
# 延迟求值，移入 TYPE_CHECKING 零行为变更、彻底断开运行时反向依赖。
if TYPE_CHECKING:
    from quant_swarm.core.config import FrozenThresholds

from qledger.events import JUDGE_CONFIG_CHANGED

class CrossJudgeSegmentError(ValueError):
    """跨裁判版本的评分直接比较被拒绝。"""


class UnapprovedJudgeChangeError(ValueError):
    """未带审批的裁判阈值变更被拒绝。"""


class JudgeLineage:
    """按裁判阈值内容哈希跟踪版本段。

    第一次观测记为段 1（冷启动不是变更）；此后阈值内容哈希变化即写
    `judge_config_changed`，段号 +1，派生新 judge_anchor。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._served_hash: str = ""
        self._segment: int = 1
        self._anchor: str = ""

    def observe(
        self,
        thresholds: FrozenThresholds,
        *,
        event_log=None,
        reason: str = "",
        approval_ref: str = "",
        trace_id: str = "",
    ) -> Optional[str]:
        """记录一次裁判阈值观测；变更时返回新 judge_anchor，否则 None。

        注意：本方法只「观测」——真正的「变更」必须走 audit_judge_change
        完成审批留痕；这里观测到哈希变化时，若未带审批号则写告警事件，
        但不擅自放行（调用方负责先审批）。
        """
        new_hash = thresholds.content_hash()
        with self._lock:
            if not self._served_hash:
                self._served_hash = new_hash
                self._anchor = f"judge@{new_hash[:12]}@seg1"
                return None  # 冷启动不是变更

            if new_hash == self._served_hash:
                return None

            prev_hash = self._served_hash
            self._served_hash = new_hash
            self._segment += 1
            anchor = f"judge@{new_hash[:12]}@seg{self._segment}"
            self._anchor = anchor
            payload = {
                "previous_judge_hash": prev_hash,
                "judge_hash": new_hash,
                "segment": self._segment,
                "judge_anchor": anchor,
                "reason": reason,
                "approval_ref": approval_ref,
                "trace_id": trace_id,
                "note": "裁判阈值变更，评分序列按新段重新开始",
            }
            if event_log is not None:
                event_log.append(JUDGE_CONFIG_CHANGED, payload)
            return anchor

    def judge_hash(self) -> str:
        with self._lock:
            return self._served_hash

    def segment(self) -> int:
        with self._lock:
            return self._segment

    def judge_anchor(self) -> str:
        """当前裁判段的 judge_anchor（冷启动也有稳定标识）。"""
        with self._lock:
            if self._anchor:
                return self._anchor
            return f"judge@{self._served_hash[:12]}@seg{self._segment}"


def judge_config_key(judge_anchor: str) -> str:
    """评分序列的裁判段 key：judge_anchor 相同才可比。"""
    return judge_anchor


@dataclass(frozen=True)
class JudgeScorePoint:
    """裁判评分序列中的一个点；judge_anchor 相同才可比。"""

    seq: int
    judge_anchor: str
    score: float = 0.0

    @property
    def config_key(self) -> str:
        return self.judge_anchor

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seq": self.seq, "judge_anchor": self.judge_anchor,
            "score": self.score,
        }


def judge_segment_scores(
    points: List[JudgeScorePoint],
) -> Dict[str, List[JudgeScorePoint]]:
    """按 judge_anchor 分段；段内保持原顺序。"""
    segments: Dict[str, List[JudgeScorePoint]] = {}
    for point in points:
        segments.setdefault(point.judge_anchor, []).append(point)
    return segments


def assert_same_judge_segment(
    left: JudgeScorePoint, right: JudgeScorePoint,
) -> None:
    """跨裁判段断点检验硬拒绝（负向对照可测）。"""
    if left.judge_anchor != right.judge_anchor:
        raise CrossJudgeSegmentError(
            f"跨裁判段禁止比较：{left.judge_anchor}(seq={left.seq}) vs "
            f"{right.judge_anchor}(seq={right.seq})；请先按段切分")


def assert_judge_series_same_segment(points: List[JudgeScorePoint]) -> None:
    """整段裁判评分序列断言：出现第二个 judge_anchor 即拒绝。"""
    anchors = {p.judge_anchor for p in points}
    if len(anchors) > 1:
        raise CrossJudgeSegmentError(
            f"评分序列含 {len(anchors)} 个裁判段，禁止跨段比较: "
            f"{sorted(anchors)}")


def audit_judge_change(
    event_log,
    *,
    previous: FrozenThresholds,
    next_: FrozenThresholds,
    reason: str,
    approval_ref: str,
    trace_id: str = "",
) -> Dict[str, Any]:
    """记录一次**显式、带审批**的裁判阈值变更。

    纪律：裁判是系统正确性锚点，改裁判必须像 provider 切换一样——
    没有 reason + approval_ref 直接拒绝，绝不静默改判据。
    """
    if not reason or not approval_ref:
        raise UnapprovedJudgeChangeError(
            "裁判阈值变更必须提供 reason 与 approval_ref（禁止未审批改判据）")
    prev_hash = previous.content_hash()
    next_hash = next_.content_hash()
    if prev_hash == next_hash:
        # 无实质变化，仍可留痕但不视为变更。
        return {
            "changed": False,
            "previous_judge_hash": prev_hash,
            "judge_hash": next_hash,
        }
    payload = {
        "changed": True,
        "previous_judge_hash": prev_hash,
        "judge_hash": next_hash,
        "reason": reason,
        "approval_ref": approval_ref,
        "trace_id": trace_id,
        "note": "裁判阈值变更已审批留痕；历史评分按新段切分重算",
    }
    if event_log is not None:
        event_log.append(JUDGE_CONFIG_CHANGED, payload)
    return payload


__all__ = [
    "JudgeLineage", "JudgeScorePoint", "judge_config_key",
    "judge_segment_scores", "assert_same_judge_segment",
    "assert_judge_series_same_segment", "audit_judge_change",
    "CrossJudgeSegmentError", "UnapprovedJudgeChangeError",
]

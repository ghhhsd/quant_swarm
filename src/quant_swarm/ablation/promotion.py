"""
晋升/降级协议（v3.3 修正）。

v3.3 新增：
1. 僵尸层淘汰：弱证据 + 累计批次 >= ZOMBIE_THRESHOLD + 观测效应 <= 0
   → DEMOTE_AND_ARCHIVE（从候选层归档）
2. 项目级成功判据：截止日期到了，要么晋升，要么归档，不能无限挂
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
import time

from quant_swarm.ablation.layer_state import (
    LayerStatus, TransitionAction, StateTransition, LayerStateRegistry,
)
from quant_swarm.ablation.comparator import AblationResult
from quant_swarm.ablation.efficacy_budget import EfficacyBudget
from quant_swarm.core.config import GLOBAL_PROJECT_CRITERIA

# v4.2 起 PROJECT_SUCCESS_CRITERIA 冻结为 FrozenProjectCriteria 对象，
# 旧的 dict 式 PROJECT_SUCCESS_CRITERIA 已不存在。保留历史名以便兼容
# 可能注入 dict 的测试。
PROJECT_SUCCESS_CRITERIA = GLOBAL_PROJECT_CRITERIA
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import PROMOTION_DECISION_NO_CHANGE, SUCCESS_CRITERIA_FAILED, ZOMBIE_LAYER_ARCHIVED

# 僵尸层阈值：从功效预算反推
def compute_zombie_threshold(budget: EfficacyBudget) -> int:
    """
    僵尸层阈值：若该层有 mde 大小的真实效应，
    需要多少批次才能以 power=0.8 检出？超过这个批次仍无正证据，归档。
    """
    return budget.required_batches() * 2  # 2 倍安全边际


@dataclass
class PromotionDecision:
    layer: str
    action: TransitionAction
    from_state: LayerStatus
    to_state: LayerStatus
    reason: str
    evidence_snapshot: Dict
    transition: Optional[StateTransition] = None

    def to_dict(self) -> Dict:
        return {
            "layer": self.layer,
            "action": self.action.value,
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "reason": self.reason,
            "evidence_snapshot": self.evidence_snapshot,
            "transition_hash": (self.transition.event_hash
                                if self.transition else None),
        }

    def summary(self) -> str:
        return (
            f"[{self.action.value.upper()}] {self.layer}: "
            f"{self.from_state.value} → {self.to_state.value} "
            f"({self.reason})"
        )


class PromotionProtocol:
    def __init__(self, state_registry: LayerStateRegistry,
                 event_log: Optional[EventLog] = None):
        self.state_registry = state_registry
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def evaluate(self, result: AblationResult,
                 budget: Optional[EfficacyBudget] = None,
                 cumulative_batches: int = 0) -> PromotionDecision:
        """
        评估消融结果，给出晋升/降级决策。

        v3.3 新增参数：
        - budget：功效预算（用于计算僵尸层阈值）
        - cumulative_batches：该层累计消融批次数
        """
        layer = result.layer
        current_state = self.state_registry.get_state(layer)
        if current_state is None:
            raise ValueError(
                f"层 {layer} 未注册，无法决策。"
                f"先 register(layer, LayerStatus.CANDIDATE)"
            )

        evidence_strength = result.evidence_strength
        observed_effect = result.overall_power.observed_effect
        zero_threshold = 0.01

        evidence_snapshot = {
            "evidence_strength": evidence_strength,
            "observed_effect": observed_effect,
            "cumulative_batches": cumulative_batches,
            "note": result.note,
        }

        # ---- v3.3 新增：僵尸层淘汰 ----
        if budget is not None and evidence_strength == "weak":
            zombie_threshold = compute_zombie_threshold(budget)
            if (cumulative_batches >= zombie_threshold
                    and observed_effect <= zero_threshold):
                action = TransitionAction.DEMOTE
                to_state = LayerStatus.CANDIDATE
                reason = (
                    f"僵尸层淘汰：{cumulative_batches} 批次仍无正证据 "
                    f"(阈值 {zombie_threshold})，观测效应 "
                    f"{observed_effect:.3f} <= {zero_threshold}"
                )
                # 记录归档事件
                self.event_log.append(ZOMBIE_LAYER_ARCHIVED, {
                    "layer": layer,
                    "cumulative_batches": cumulative_batches,
                    "zombie_threshold": zombie_threshold,
                    "reason": reason,
                })
                transition = self.state_registry.transition(
                    layer=layer, to_state=to_state, action=action,
                    reason=reason, evidence_snapshot=evidence_snapshot,
                )
                return PromotionDecision(
                    layer=layer, action=action,
                    from_state=current_state, to_state=to_state,
                    reason=reason, evidence_snapshot=evidence_snapshot,
                    transition=transition,
                )

        # ---- v3.3 新增：项目级成功判据检查 ----
        # 如果截止日期到了，必须晋升或归档，不能无限挂
        criteria = PROJECT_SUCCESS_CRITERIA.get(layer)
        if criteria is not None:
            # 兼容 dict 与 FrozenProjectCriteria.get() 返回的 ProjectCriteria
            if isinstance(criteria, dict):
                deadline = criteria.get("deadline_batches", 999)
                threshold = criteria["threshold"]
            else:
                deadline = criteria.deadline_days  # 天近似批次（沿用既有简化）
                threshold = criteria.threshold
            if cumulative_batches >= deadline:
                if observed_effect < threshold:
                    action = TransitionAction.DEMOTE
                    to_state = LayerStatus.CANDIDATE
                    reason = (
                        f"项目级成功判据未达标：观测效应 "
                        f"{observed_effect:.3f} < 阈值 "
                        f"{threshold}，归档"
                    )
                    self.event_log.append(SUCCESS_CRITERIA_FAILED, {
                        "layer": layer,
                        "observed_effect": observed_effect,
                        "threshold": threshold,
                    })
                    transition = self.state_registry.transition(
                        layer=layer, to_state=to_state, action=action,
                        reason=reason, evidence_snapshot=evidence_snapshot,
                    )
                    return PromotionDecision(
                        layer=layer, action=action,
                        from_state=current_state, to_state=to_state,
                        reason=reason, evidence_snapshot=evidence_snapshot,
                        transition=transition,
                    )

        # ---- 现有四象限决策 ----
        if evidence_strength == "strong":
            if observed_effect > zero_threshold:
                action = TransitionAction.PROMOTE
                to_state = LayerStatus.MAIN
                reason = (
                    f"强证据 + 正增益 (effect={observed_effect:.3f} > "
                    f"{zero_threshold}) → 晋升主干"
                )
            elif observed_effect < -zero_threshold:
                action = TransitionAction.DEMOTE
                to_state = LayerStatus.CANDIDATE
                reason = (
                    f"强证据 + 负增益 (effect={observed_effect:.3f} < "
                    f"{-zero_threshold}) → 降级候选"
                )
            else:
                action = TransitionAction.KEEP_CANDIDATE
                to_state = current_state
                reason = (
                    f"强证据但零增益 (|effect| <= {zero_threshold}) → "
                    f"保持现状"
                )
        else:
            if current_state == LayerStatus.MAIN:
                action = TransitionAction.KEEP_MAIN
                reason = f"弱证据 (批次不足/功效不足)，保持主干: {result.note}"
            else:
                action = TransitionAction.KEEP_CANDIDATE
                reason = f"弱证据 (批次不足/功效不足)，保持候选: {result.note}"
            to_state = current_state

        transition = None
        if to_state != current_state:
            transition = self.state_registry.transition(
                layer=layer, to_state=to_state, action=action,
                reason=reason, evidence_snapshot=evidence_snapshot,
            )
        else:
            self.event_log.append(PROMOTION_DECISION_NO_CHANGE, {
                "layer": layer, "action": action.value,
                "reason": reason,
                "evidence_snapshot": evidence_snapshot,
            })

        return PromotionDecision(
            layer=layer, action=action,
            from_state=current_state, to_state=to_state,
            reason=reason, evidence_snapshot=evidence_snapshot,
            transition=transition,
        )
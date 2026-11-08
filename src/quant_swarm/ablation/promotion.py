"""
晋升/降级协议。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional

from ablation.layer_state import (
    LayerStatus, TransitionAction, StateTransition, LayerStateRegistry,
)
from ablation.comparator import AblationResult
from core.event_log import EventLog, GLOBAL_EVENT_LOG


@dataclass
class PromotionDecision:
    """晋升/降级决策。"""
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
    """晋升/降级协议。"""

    def __init__(self, state_registry: LayerStateRegistry,
                 event_log: Optional[EventLog] = None):
        self.state_registry = state_registry
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def evaluate(self, result: AblationResult) -> PromotionDecision:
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
            "observed_power": result.overall_power.observed_power,
            "target_power": result.overall_power.target_power,
            "available_batches": result.overall_power.available_batches,
            "required_batches": result.overall_power.required_batches,
            "by_regime": {
                k: {
                    "strength": v.evidence_strength,
                    "effect": v.observed_effect,
                } for k, v in result.by_regime.items()
            },
            "portfolio_config": result.portfolio_config,
            "note": result.note,
        }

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
            self.event_log.append("promotion_decision_no_change", {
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

    def evaluate_batch(
            self, results: List[AblationResult]) -> List[PromotionDecision]:
        return [self.evaluate(r) for r in results]
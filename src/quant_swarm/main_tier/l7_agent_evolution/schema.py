"""L7 数据结构定义。所有 dataclass 为 frozen，事件 payload 直接由 to_dict() 生成。"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional, Dict, Any, List
from enum import Enum


class SkillLayer(str, Enum):
    EVOLVABLE = "evolvable"
    INVARIANT = "invariant"


class LearningAction(str, Enum):
    APPEND = "append"
    RETRACT = "retract"


class SerializationStatus(str, Enum):
    ACQUIRED = "acquired"
    QUEUED = "queued"
    SKIPPED = "skipped"


class SecondLayerStatus(str, Enum):
    PENDING_VERIFICATION = "pending_verification"
    WITHIN_SKILL_SHIFT = "within_skill_shift"
    INSUFFICIENT_SAMPLE = "insufficient_sample"
    SKIPPED_COLD_START = "skipped_cold_start"


@dataclass(frozen=True)
class NightlyGrade:
    date: str
    fid: str
    debate_quality: float
    codegen_quality: float
    realized_sharpe_raw: float
    realized_sharpe_adjusted: float
    regime: str
    root_cause: Optional[str]
    event_log_ref: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PromptLearning:
    proposal_id: str
    target_skill: str
    action: LearningAction
    content: str
    justification: str
    confidence: float
    content_hash: str
    batch_id: str
    proposed_at: str
    referenced_facts: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["action"] = self.action.value
        return d


@dataclass(frozen=True)
class VerificationDecision:
    proposal_id: str
    target_skill: str
    review_round: int
    significant: bool
    shift: float
    p_value: float
    effect_size: float
    sample_before: int
    sample_after: int
    reviewed_at: str
    counted_in_n: bool

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class GateDecision:
    proposal_id: str
    applied: bool
    reason: str
    schema_ok: bool
    schema_reject_reason: Optional[str] = None
    second_layer: str = SecondLayerStatus.PENDING_VERIFICATION.value
    within_skill_stat: Optional[Dict[str, Any]] = None
    serialization_status: str = SerializationStatus.SKIPPED.value
    queue_position: Optional[int] = None
    shadow_applied: bool = False
    shadow_id: Optional[str] = None
    compensation_event_ref: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
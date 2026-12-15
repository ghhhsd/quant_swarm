"""L7 数据结构定义。所有 dataclass 为 frozen，事件 payload 直接由 to_dict() 生成。"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Optional, Dict, Any, List


class SkillLayer(str, Enum):
    """Skill 层类型（对齐 Agent Skills 标准的 evolvable / invariant 区分）。"""
    EVOLVABLE = "evolvable"
    INVARIANT = "invariant"


class LearningAction(str, Enum):
    """Learnings 动作类型。"""
    APPEND = "append"
    RETRACT = "retract"


class SerializationStatus(str, Enum):
    """串行化状态（新刀1a）。"""
    ACQUIRED = "acquired"    # 获取锁成功
    QUEUED = "queued"        # 排队等待
    SKIPPED = "skipped"      # 跳过（如 Schema 失败）


class SecondLayerStatus(str, Enum):
    """门控第二层状态（within-skill 复核）。"""
    PENDING_VERIFICATION = "pending_verification"  # 已 shadow-apply，待复核
    WITHIN_SKILL_SHIFT = "within_skill_shift"      # 复核完成
    INSUFFICIENT_SAMPLE = "insufficient_sample"    # 样本不足
    SKIPPED_COLD_START = "skipped_cold_start"      # 冷启动跳过


@dataclass(frozen=True)
class NightlyGrade:
    """夜间评分记录。数值全部由代码计算，LLM 只负责 root_cause 标签。"""
    date: str
    fid: str
    debate_quality: float          # 0-1，辩论分歧度映射
    codegen_quality: float         # 0-1，编码是否通过 L4/L5
    realized_sharpe_raw: float     # 原始净 Sharpe（供审计）
    realized_sharpe_adjusted: float  # regime-adjusted 后，进评分用这个
    regime: str                    # "bull" / "bear" / "sideways"
    root_cause: Optional[str]      # LLM 归因标签
    event_log_ref: str             # 指向 event_log 权威事件

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PromptLearning:
    """Prompt Learning 提案。"""
    proposal_id: str               # 撤回主键，格式 {batch_id}:{skill}:{hash[:8]}:{seq}
    target_skill: str              # 必须是 evolvable 层
    action: LearningAction
    content: str                   # 20-300 字
    justification: str             # >= 40 字，含至少一个数字
    confidence: float
    content_hash: str              # sha256，只做内容查重，不当主键
    batch_id: str                  # 季度批次标识
    proposed_at: str               # ISO 时间戳
    referenced_facts: Dict[str, float] = field(default_factory=dict)  # 新刀6
    # v5.7 E1：提案的作用面。默认只写经验层；若被设为契约文件，
    # PromptGate 经 ContractGuard 拒绝并留痕（断言 1）。
    target_artifact: str = "LEARNINGS.md"
    # v5.7 E2：作用域治理。默认 skill_global（向后兼容）；非法值由
    # PromptGate._check_schema 确定性拒绝（fail-closed）。
    scope: str = "skill_global"
    scope_value: str = ""   # family 名或 regime 名，按 scope 解释

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["action"] = self.action.value
        return d


@dataclass(frozen=True)
class VerificationDecision:
    """每次复核都写，含 significant 的 true/false 两种（新刀3）。"""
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
    counted_in_n: bool             # 是否计入 N 口径

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class GateDecision:
    """门控决策。"""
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
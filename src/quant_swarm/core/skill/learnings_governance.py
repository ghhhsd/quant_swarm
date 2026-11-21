"""Learnings 经验层运行时治理（v5.7 E2）：纯逻辑，无 I/O、无事件依赖。

四块治理能力（全部确定性，可单测）：
1. 作用域 scope：skill_global / family_scoped / regime_scoped。
   - 不匹配的任务上下文 → 经验不注入（防止窄条件经验错误迁移）；
   - regime_scoped 命中时带"仅在 X 验证通过"显式标注；
   - 未知 scope 一律 fail-closed（不注入）。
2. 容量与老化：max_items 硬上限 + decay_window 未命中淘汰；
   - 淘汰决策是纯函数，写事件由调用方（SkillStateTracker）负责。
3. 冲突检测：确定性关键词方向对立 + 同一主题命中 → 互斥经验对；
   - 命中进人工清算队列，不自动转正（E2）。
4. 评估锚点准入：由 core.skill.spec.assert_evolution_allowed 提供（E3）。

设计纪律：本模块只做"判断"，不写事件、不读文件。任何副作用都在调用方，
保证负向对照测试可以脱离 EventLog 直接验证判定逻辑。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple


class LearningScope(str, Enum):
    """Learning 作用域三级（对齐三方评审的三分法）。"""
    SKILL_GLOBAL = "skill_global"      # 该 Skill 普适，总是注入
    FAMILY_SCOPED = "family_scoped"    # 仅特定因子家族有效
    REGIME_SCOPED = "regime_scoped"    # 仅在特定 regime 窗口验证通过


VALID_SCOPES: Set[str] = {s.value for s in LearningScope}


def normalize_scope(scope: str) -> Optional[str]:
    """规范化 scope；非法返回 None（调用方据此拒绝，fail-closed）。"""
    value = str(scope or LearningScope.SKILL_GLOBAL.value).strip().lower()
    return value if value in VALID_SCOPES else None


@dataclass(frozen=True)
class ScopeContext:
    """任务上下文：用于判定 scoped learning 是否可注入。"""
    family: str = ""
    regime: str = ""

    @staticmethod
    def normalize(value: str) -> str:
        return str(value or "").strip().lower()


@dataclass(frozen=True)
class ScopedLearning:
    """带作用域元数据的 Learning（过滤/标注的最小单元）。"""
    proposal_id: str
    content: str
    scope: str = LearningScope.SKILL_GLOBAL.value
    scope_value: str = ""
    content_hash: str = ""

    def is_valid(self) -> bool:
        return normalize_scope(self.scope) is not None


def scope_allows(learning: ScopedLearning, ctx: ScopeContext) -> bool:
    """作用域过滤：不匹配返回 False。

    - skill_global：总是放行；
    - family_scoped：ctx.family 必须等于 scope_value；
    - regime_scoped：ctx.regime 必须等于 scope_value；
    - 非法 scope：一律拒绝（fail-closed，不把未知经验当普适经验注入）。
    """
    scope = normalize_scope(learning.scope)
    if scope is None:
        return False
    if scope == LearningScope.SKILL_GLOBAL.value:
        return True
    if scope == LearningScope.FAMILY_SCOPED.value:
        return ScopeContext.normalize(ctx.family) == ScopeContext.normalize(
            learning.scope_value)
    # regime_scoped
    return ScopeContext.normalize(ctx.regime) == ScopeContext.normalize(
        learning.scope_value)


def injectable_text(learning: ScopedLearning, ctx: ScopeContext) -> Optional[str]:
    """返回可注入 prompt 的文本；不匹配返回 None。

    regime_scoped 命中时显式标注"仅在 X 验证通过"——把三方评审的口头约束
    落成 prompt 肉眼可见的限定语，避免窄经验被误读为普适规律。
    """
    if not scope_allows(learning, ctx):
        return None
    scope = normalize_scope(learning.scope)
    if scope == LearningScope.REGIME_SCOPED.value:
        return f"【仅在 {learning.scope_value} 验证通过】{learning.content}"
    if scope == LearningScope.FAMILY_SCOPED.value:
        return f"【仅适用于 {learning.scope_value} 家族】{learning.content}"
    return learning.content


# ---------------------------------------------------------------------------
# 容量与老化
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ArchiveDecision:
    """一条淘汰决策（由调用方写成 learnings_archived 事件）。"""
    proposal_id: str
    content_hash: str
    reason: str            # "capacity_exceeded" | "decayed"

    def to_dict(self) -> Dict[str, str]:
        return {
            "proposal_id": self.proposal_id,
            "content_hash": self.content_hash,
            "reason": self.reason,
        }


def select_for_archive(
    entries: Sequence[ScopedLearning],
    *,
    max_items: int,
    decay_window: int,
    current_round: int,
    last_hit_round: Optional[Dict[str, int]] = None,
) -> List[ArchiveDecision]:
    """选出应淘汰的条目（保持 entries 插入顺序 = FIFO 淘汰最旧）。

    规则（先老化、后容量）：
    1. 老化：current_round - last_hit(pid) >= decay_window → decayed；
       last_hit 缺失视为 0（从未命中，第 decay_window 期即淘汰）。
    2. 容量：老化后仍 > max_items → 按插入顺序淘汰最旧的 capacity_exceeded。
    3. max_items <= 0 表示不限制（兼容未配置策略的历史 Skill）。
    """
    hits = last_hit_round or {}
    decisions: List[ArchiveDecision] = []
    surviving: List[ScopedLearning] = []

    for entry in entries:
        last = int(hits.get(entry.proposal_id, 0))
        if decay_window > 0 and (current_round - last) >= decay_window:
            decisions.append(ArchiveDecision(
                entry.proposal_id, entry.content_hash, "decayed"))
        else:
            surviving.append(entry)

    if max_items > 0 and len(surviving) > max_items:
        excess = len(surviving) - max_items
        for entry in surviving[:excess]:
            decisions.append(ArchiveDecision(
                entry.proposal_id, entry.content_hash, "capacity_exceeded"))
    return decisions


# ---------------------------------------------------------------------------
# 冲突检测（确定性，不依赖 LLM）
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ConflictPair:
    """一对互斥经验（进人工清算队列）。"""
    new_proposal_id: str
    existing_proposal_id: str
    subject: str
    new_direction: str
    existing_direction: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "new_proposal_id": self.new_proposal_id,
            "existing_proposal_id": self.existing_proposal_id,
            "subject": self.subject,
            "new_direction": self.new_direction,
            "existing_direction": self.existing_direction,
        }


# 方向对立词对：命中同一主题 + 相反方向 → 互斥。
_OPPOSITE_DIRECTIONS: Tuple[frozenset, ...] = (
    frozenset({"收紧", "放宽"}),
    frozenset({"提高", "降低"}),
    frozenset({"增加", "减少"}),
    frozenset({"扩大", "缩小"}),
    frozenset({"延长", "缩短"}),
    frozenset({"提前", "推迟"}),
    frozenset({"上调", "下调"}),
    frozenset({"启用", "关闭"}),
)

# 主题词：量化经验的高频可操作对象。只有同一主题才可能冲突。
_SUBJECT_TERMS: Tuple[str, ...] = (
    "窗口", "阈值", "仓位", "期数", "样本", "频率", "权重", "止损",
    "滑点", "调仓", "置信", "铰链", "触发", "入场", "出场", "杠杆",
)


def _directions(text: str) -> Set[str]:
    return {w for w in _flatten_direction_words() if w in text}


def _flatten_direction_words() -> Tuple[str, ...]:
    return tuple(w for pair in _OPPOSITE_DIRECTIONS for w in pair)


def _subjects(text: str) -> Set[str]:
    return {s for s in _SUBJECT_TERMS if s in text}


def detect_conflict(
    new: ScopedLearning, existing: Iterable[ScopedLearning],
) -> Optional[ConflictPair]:
    """检测互斥经验对；命中第一个即返回（人工作为清算终审）。

    判定条件（保守，避免误伤）：
    - 新/旧经验共享至少一个主题词；
    - 新/旧经验在该主题上出现相反方向词（如"收紧窗口" vs "放宽窗口"）。
    同一方向的重复经验不算冲突（那是冗余，由内容去重处理）。
    """
    new_dirs = _directions(new.content)
    new_subjects = _subjects(new.content)
    if not new_dirs or not new_subjects:
        return None
    for old in existing:
        if old.proposal_id == new.proposal_id:
            continue
        shared = new_subjects & _subjects(old.content)
        if not shared:
            continue
        old_dirs = _directions(old.content)
        for nd in new_dirs:
            for od in old_dirs:
                if nd == od:
                    continue
                if frozenset({nd, od}) in _OPPOSITE_DIRECTIONS:
                    return ConflictPair(
                        new_proposal_id=new.proposal_id,
                        existing_proposal_id=old.proposal_id,
                        subject=sorted(shared)[0],
                        new_direction=nd, existing_direction=od,
                    )
    return None

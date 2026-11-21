"""L7.1 SkillStateTracker：从 event_log 投影出每个 Skill 的当前 Learnings。

v3 修正：
- 新刀2：单一 List[Tuple[proposal_id, content]] 结构，杜绝 List/Set zip 错位。
- 新刀3：降权查全量 verification_result 事件（含 significant=false），不只查"通过"事件。

v5.3 修正：
- EventLog.query() 不支持 filter/limit，改为 query(type) + 客户端过滤。
"""
from __future__ import annotations

from typing import Dict, List, Tuple, Optional

from core.skill.schema import Skill
from core.skill.registry import SkillRegistry

from .frozen_params import VERIFICATION_PARAMS


def _query_with_filter(event_log, event_type: str,
                       filter_dict: Dict) -> List:
    """客户端过滤（EventLog.query 不支持 filter）。"""
    events = event_log.query(event_type)
    return [e for e in events
            if all(e.payload.get(k) == v for k, v in filter_dict.items())]


def _is_pending(event_log, applied_event) -> bool:
    """applied 事件是否已 verified（append-only 用新事件覆盖状态）。"""
    proposal_id = applied_event.payload.get("proposal_id")
    if not proposal_id:
        # 兼容旧 FakeLog / 历史事件：没有 proposal_id 时沿用 verified 字段
        return applied_event.payload.get("verified", False) is False
    verified = _query_with_filter(
        event_log, "prompt_learning_verified", {"proposal_id": proposal_id})
    return not verified


def _pending_applied(event_log, skill_name: Optional[str] = None) -> List:
    """取未 verified 的 applied 事件；skill_name 为空时取全部。"""
    filters = {"target_skill": skill_name} if skill_name else {}
    applied = _query_with_filter(event_log, "prompt_learning_applied", filters)
    return [e for e in applied if _is_pending(event_log, e)]


class SkillStateTracker:
    """Skill 状态跟踪（事件流投影，不独立存储）。"""

    def __init__(self, event_log, skill_registry: SkillRegistry):
        self._event_log = event_log
        self._skill_registry = skill_registry
        # 【新刀2】单一结构：skill -> [(proposal_id, content)]
        self._learnings: Dict[str, List[Tuple[str, str]]] = {}

    # ---- 投影重建 ---------------------------------------------------------
    def rebuild(self) -> None:
        """从事件流重建每个 Skill 的当前 Learnings。"""
        self._learnings = {}
        # 1) 应用 applied 事件（按事件顺序）
        for event in self._event_log.query("prompt_learning_applied"):
            p = event.payload
            self._learnings.setdefault(p["target_skill"], []).append(
                (p["proposal_id"], p["content"])
            )
        # 2) 应用 retracted 事件（按 proposal_id 精确移除，无错位风险）
        for event in self._event_log.query("prompt_learning_retracted"):
            p = event.payload
            skill = p["target_skill"]
            pid = p["proposal_id"]
            if skill in self._learnings:
                self._learnings[skill] = [
                    (qid, c) for qid, c in self._learnings[skill] if qid != pid
                ]

    # ---- 原始 Learnings（不过滤降权）-------------------------------------
    def get_all_learnings(self, skill_name: str) -> List[Tuple[str, str]]:
        """返回该 Skill 的全部 Learnings（不过滤降权）。"""
        return list(self._learnings.get(skill_name, []))

    # ---- 有效 Learnings（按边际贡献降权，新刀3）--------------------------
    def get_active_learnings(self, skill_name: str) -> List[Tuple[str, str]]:
        """返回 (proposal_id, content) 列表，但按边际贡献过滤。

        - 对每条 Learnings，查它的全量 verification_result 事件
        - 若最近连续 K 次（默认 K=2）均 significant=False，降权（不注入）
        - 降权不删除，保留在事件流里供审计
        """
        result: List[Tuple[str, str]] = []
        k = VERIFICATION_PARAMS.retract_after_consecutive_nonsignificant
        for pid, content in self._learnings.get(skill_name, []):
            verifications = _query_with_filter(
                self._event_log, "prompt_learning_verification_result",
                {"proposal_id": pid})
            if len(verifications) >= k:
                recent = verifications[-k:]
                if not any(v.payload["significant"] for v in recent):
                    continue  # 连续 K 次不显著，降权（不注入）
            result.append((pid, content))
        return result

    # ---- 注入后的 Skill 实例 ---------------------------------------------
    def get_current_skill(self, skill_name: str,
                          mode: str = "active") -> Optional[Skill]:
        """获取注入 Learnings 后的 Skill。

        从 Registry.get 拿 base，再调 Skill 自己的 inject_learnings。
        Registry 不新增方法，调用方不受影响。
        """
        base = self._skill_registry.get(skill_name)
        if base is None:
            return None
        learnings = "\n".join(c for _, c in self.get_active_learnings(skill_name))
        if not learnings:
            return base
        return base.inject_learnings(learnings, mode=mode)

    # ---- 供 PromptGate 使用 ----------------------------------------------
    def is_pending_verification(self, proposal_id: str) -> bool:
        """该 proposal 是否已 applied 但未 verified。"""
        applied = _query_with_filter(
            self._event_log, "prompt_learning_applied",
            {"proposal_id": proposal_id})
        if not applied:
            return False
        return _is_pending(self._event_log, applied[0])

    def count_reviews(self, proposal_id: str) -> int:
        """该 proposal 已复核次数。"""
        return len(_query_with_filter(
            self._event_log, "prompt_learning_verification_result",
            {"proposal_id": proposal_id}))

# TODO(v5.3): rebuild() 是全量投影，事件流到百万级时需增量重建。
#   为什么：v5.1 的 FactorMemory 也是全量投影，大事件流性能未压测。
#   预期阶段：P4（L7 上线后）
#   关联组件：core/memory/factor_memory.py（同构）
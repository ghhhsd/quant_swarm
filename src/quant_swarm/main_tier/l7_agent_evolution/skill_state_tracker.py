"""L7.1 SkillStateTracker：从 event_log 投影出每个 Skill 的当前 Learnings。

v3 修正：
- 新刀2：单一 List[Tuple[proposal_id, content]] 结构，杜绝 List/Set zip 错位。
- 新刀3：降权查全量 verification_result 事件（含 significant=false），不只查"通过"事件。

v5.3 修正：
- EventLog.query() 不支持 filter/limit，改为 query(type) + 客户端过滤。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Tuple, Optional, Set

from quant_swarm.core.skill.schema import Skill
from quant_swarm.core.skill.registry import SkillRegistry
from quant_swarm.core.skill.learnings_governance import (
    LearningScope, ScopeContext, ScopedLearning, injectable_text,
    normalize_scope, select_for_archive,
)

from .frozen_params import VERIFICATION_PARAMS

from quant_swarm.core.events import LEARNINGS_ARCHIVED, LEARNINGS_REVIVED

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
        # v5.7 E2：每条 Learning 的作用域元数据 skill -> {pid: ScopedLearning}
        self._scoped: Dict[str, Dict[str, ScopedLearning]] = {}
        # v5.7 E2：归档集（被容量/老化淘汰，可复活）skill -> {pid: reason}
        self._archived: Dict[str, Dict[str, str]] = {}
        # v5.7 E2：清算队列（互斥经验未放行）skill -> set(pid)
        self._in_clearance: Dict[str, Set[str]] = {}

    # ---- 投影重建 ---------------------------------------------------------
    def rebuild(self) -> None:
        """从事件流重建每个 Skill 的当前 Learnings。"""
        self._learnings = {}
        self._scoped = {}
        self._archived = {}
        self._in_clearance = {}
        # 1) 应用 applied 事件（按事件顺序）
        for event in self._event_log.query("prompt_learning_applied"):
            p = event.payload
            skill = p["target_skill"]
            pid = p["proposal_id"]
            self._learnings.setdefault(skill, []).append((pid, p["content"]))
            # scope 元数据：旧事件无 scope → 默认 skill_global（向后兼容）
            scope = normalize_scope(p.get("scope", LearningScope.SKILL_GLOBAL.value)) \
                or LearningScope.SKILL_GLOBAL.value
            self._scoped.setdefault(skill, {})[pid] = ScopedLearning(
                proposal_id=pid, content=p["content"], scope=scope,
                scope_value=str(p.get("scope_value", "")),
                content_hash=str(p.get("content_hash", "")),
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
            self._scoped.get(skill, {}).pop(pid, None)
        # 3) v5.7 E2：归档 / 复活（append-only 用新事件覆盖状态）
        for event in self._event_log.query("learnings_archived"):
            p = event.payload
            skill, pid = p["target_skill"], p["proposal_id"]
            self._archived.setdefault(skill, {})[pid] = p.get("reason", "archived")
        for event in self._event_log.query("learnings_revived"):
            p = event.payload
            self._archived.get(p["target_skill"], {}).pop(p["proposal_id"], None)
        # 4) v5.7 E2：清算队列（detected 入队，cleared 出队）
        for event in self._event_log.query("learning_conflict_detected"):
            p = event.payload
            self._in_clearance.setdefault(p["target_skill"], set()).add(
                p["new_proposal_id"])
        for event in self._event_log.query("learning_conflict_cleared"):
            p = event.payload
            self._in_clearance.get(p["target_skill"], set()).discard(
                p["new_proposal_id"])

    # ---- 原始 Learnings（不过滤降权）-------------------------------------
    def get_all_learnings(self, skill_name: str) -> List[Tuple[str, str]]:
        """返回该 Skill 当前状态的全部 Learnings（不过滤边际降权）。

        v5.7 E2：归档项（learnings_archived 未 revived）已移出当前状态，
        故不在此返回；撤回项同样在 rebuild 阶段移除。这与 get_active_learnings
        的区别仅在于"是否按显著性与 scope 过滤"——归档/撤回对两者都生效。
        """
        archived = self._archived.get(skill_name, {})
        return [
            (pid, c) for pid, c in self._learnings.get(skill_name, [])
            if pid not in archived
        ]

    # ---- 有效 Learnings（按边际贡献降权 + v5.7 治理）--------------------
    def get_active_learnings(
        self, skill_name: str, *, family: str = "", regime: str = "",
        apply_scope: bool = False,
    ) -> List[Tuple[str, str]]:
        """返回 (proposal_id, content) 列表，按以下顺序过滤：

        1. 归档项（learnings_archived 且未 revived）不注入；
        2. 清算队列中的互斥经验不注入（未人工放行）；
        3. 边际贡献降权：最近连续 K 次 significant=False 不注入；
        4. v5.7 E2 scope：apply_scope=True 时按 family/regime 过滤并加显式标注。

        apply_scope 默认 False —— 兼容既有调用方（orchestrator L7/r2 只传
        skill_name）。需要启用作用域治理的入口显式传 True。
        """
        archived = self._archived.get(skill_name, {})
        clearance = self._in_clearance.get(skill_name, set())
        ctx = ScopeContext(family=family, regime=regime)
        result: List[Tuple[str, str]] = []
        k = VERIFICATION_PARAMS.retract_after_consecutive_nonsignificant
        for pid, content in self._learnings.get(skill_name, []):
            if pid in archived or pid in clearance:
                continue
            verifications = _query_with_filter(
                self._event_log, "prompt_learning_verification_result",
                {"proposal_id": pid})
            if len(verifications) >= k:
                recent = verifications[-k:]
                if not any(v.payload["significant"] for v in recent):
                    continue  # 连续 K 次不显著，降权（不注入）
            if apply_scope:
                meta = self._scoped.get(skill_name, {}).get(pid)
                if meta is not None:
                    text = injectable_text(meta, ctx)
                    if text is None:
                        continue
                    content = text  # regime_scoped 带"仅在 X 验证通过"标注
            result.append((pid, content))
        return result

    # ---- v5.7 E2：容量/老化治理 ------------------------------------------
    def enforce_capacity(
        self, skill_name: str, *, max_items: int, decay_window: int = 0,
        current_round: int = 0,
        last_hit_round: Optional[Dict[str, int]] = None,
    ) -> List[dict]:
        """对当前 Learnings 执行容量/老化淘汰，写 learnings_archived 事件。

        返回被淘汰项的 payload 列表（含 proposal_id/content_hash/reason）。
        淘汰不删除原始事件，写 learnings_archived 覆盖状态，可 revive 复活。
        """
        entries = [
            self._scoped.get(skill_name, {}).get(pid, ScopedLearning(
                proposal_id=pid, content=c))
            for pid, c in self._learnings.get(skill_name, [])
        ]
        # 已归档项不再重复淘汰
        archived_ids = self._archived.get(skill_name, {})
        entries = [e for e in entries if e.proposal_id not in archived_ids]
        decisions = select_for_archive(
            entries, max_items=max_items, decay_window=decay_window,
            current_round=current_round, last_hit_round=last_hit_round)
        written: List[dict] = []
        for d in decisions:
            payload = d.to_dict()
            payload["target_skill"] = skill_name
            payload["archived_at"] = datetime.now(timezone.utc).isoformat()
            self._event_log.append(LEARNINGS_ARCHIVED, payload)
            written.append(payload)
        if written:
            self.rebuild()
        return written

    def revive(self, skill_name: str, proposal_id: str,
               *, reason: str = "manual_revive") -> bool:
        """复活归档项；命中返回 True 并写 learnings_revived 事件。"""
        if proposal_id not in self._archived.get(skill_name, {}):
            return False
        self._event_log.append(LEARNINGS_REVIVED, {
            "target_skill": skill_name, "proposal_id": proposal_id,
            "reason": reason,
        })
        self.rebuild()
        return True

    def get_archived(self, skill_name: str) -> Dict[str, str]:
        """返回该 Skill 的归档项 {pid: reason}（供复活/审计）。"""
        return dict(self._archived.get(skill_name, {}))

    def get_scoped_learnings(self, skill_name: str) -> List[ScopedLearning]:
        """返回带作用域元数据的 Learnings（供 PromptGate 冲突检测）。"""
        archived = self._archived.get(skill_name, {})
        return [
            meta for pid, meta in self._scoped.get(skill_name, {}).items()
            if pid not in archived
        ]

    def in_clearance(self, skill_name: str, proposal_id: str) -> bool:
        """该 proposal 是否仍在冲突清算队列（未人工放行）。

        直接查事件流而非依赖 rebuild 快照——append-only 队列需要实时性，
        否则 apply() 刚写入 detected 事件后，未 rebuild 的投影会漏判。
        """
        detected = _query_with_filter(
            self._event_log, "learning_conflict_detected",
            {"new_proposal_id": proposal_id, "target_skill": skill_name})
        if not detected:
            return False
        cleared = _query_with_filter(
            self._event_log, "learning_conflict_cleared",
            {"new_proposal_id": proposal_id})
        return not cleared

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
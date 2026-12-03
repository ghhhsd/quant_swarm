"""串行化：同一 skill 同一窗口只允许一条 Learnings 生效（新刀1a）。

实现：基于 event_log 的 pending applied 事件判断，不引入新存储。
进程内用 threading.Lock 保护队列操作；跨进程依赖 event_log 的 SegmentLog 单写者。
"""
from __future__ import annotations

import threading
from typing import Dict, List, Optional, Tuple

from .schema import SerializationStatus
from .skill_state_tracker import _pending_applied

from quant_swarm.core.events import PROMPT_LEARNING_QUEUED

class SerializationManager:
    """串行化锁管理。"""

    def __init__(self, event_log, on_next=None):
        self._event_log = event_log
        self._lock = threading.Lock()
        # skill -> [proposal_id, ...]，排队中的提案
        self._queues: Dict[str, List[str]] = {}
        self._on_next = on_next

    def try_acquire(self, skill_name: str,
                    proposal_id: str) -> Tuple[SerializationStatus, Optional[int]]:
        """尝试获取串行化锁。

        - 无 pending：acquire 成功，返回 (ACQUIRED, None)
        - 有 pending：入队，返回 (QUEUED, position)
        """
        with self._lock:
            pending = _pending_applied(self._event_log, skill_name)
            if not pending:
                return SerializationStatus.ACQUIRED, None
            queue = self._queues.setdefault(skill_name, [])
            if proposal_id not in queue:
                queue.append(proposal_id)
            position = queue.index(proposal_id) + 1
            if hasattr(self._event_log, "append"):
                self._event_log.append(PROMPT_LEARNING_QUEUED, {
                    "proposal_id": proposal_id,
                    "target_skill": skill_name,
                    "queue_position": position,
                })
            return SerializationStatus.QUEUED, position

    def release(self, skill_name: str,
                proposal_id: str) -> Optional[str]:
        """释放锁（复核完成或撤回后调用）。

        返回下一个排队的 proposal_id（若有），供上层触发其继续流程。
        """
        with self._lock:
            queue = self._queues.get(skill_name, [])
            if proposal_id in queue:
                queue.remove(proposal_id)
            next_id = queue[0] if queue else None
        if next_id is not None and self._on_next is not None:
            self._on_next(next_id, skill_name)
        return next_id

    def is_skill_busy(self, skill_name: str) -> bool:
        """该 skill 是否有未复核的 Learnings。"""
        return len(_pending_applied(self._event_log, skill_name)) > 0
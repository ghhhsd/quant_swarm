"""READ_ONLY 写屏障（Q87）：只读重建期间结构性零 append。

背景：Q84 只保证四类受管 Effect 在 READ_ONLY 下零 append；链 B 真跑实测
仍有 281 条组件级事件（agent_trace / llm_call_* / narrative_* / skill_graded
等）照常落库，因此「全 Saga 零 append」此前并不成立。逐组件补抑制既漏又
易漂移，故在组合根装配一处写屏障：除 ``append`` 外全部委托真实事实源，
``append`` 只返回**detached Event**（不落库、内容哈希带 RO 前缀），供调用方
继续构造内存投影，绝不伪装成事实。

- 只在 ``--replay-mode READ_ONLY`` 装配；off / RESUME 完全不经过该层；
- 底层事件计数/查询/链校验不变，读路径仍走同一真相源；
- detached Event 不得作为权威 event_ref 使用（其 hash 不在数据库里）。
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Dict, Optional

from quant_swarm.core.event_log import Event

DETACHED_PREFIX = "ro_detached:"


class ReadOnlyEventLog:
    """委托式写屏障：``append`` 不落库，其余属性委托 ``delegate``。"""

    def __init__(self, delegate: Any):
        if delegate is None:
            raise ValueError("ReadOnlyEventLog 必须有真实事实源作为 delegate")
        object.__setattr__(self, "_delegate", delegate)

    @property
    def delegate(self) -> Any:
        return self._delegate

    def append(self, event_type: str, payload: dict,
               scope: Optional[Dict[str, Any]] = None) -> Event:
        """返回 detached Event；**不调用**底层 append（零写库）。"""
        body = dict(payload)
        if scope:
            body[Event._SCOPE_KEY] = {
                k: v for k, v in scope.items()
                if k in Event.SCOPE_FIELDS and v is not None
            }
        canonical = json.dumps(
            {"event_type": event_type, "payload": body},
            sort_keys=True, default=str, ensure_ascii=False,
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return Event(
            event_type=event_type,
            payload=body,
            timestamp=time.time(),
            prev_hash="",
            content_hash=DETACHED_PREFIX + digest,
        )

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)


__all__ = ["ReadOnlyEventLog", "DETACHED_PREFIX"]

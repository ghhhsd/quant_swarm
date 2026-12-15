"""
Event 数据结构（v3.1 修正⑥：不可变）。

关键设计：
1. frozen=True，构造后不可修改。
2. content_hash 在构造后由 EventLog 赋值（用 object.__setattr__）。
3. 序列化时包含所有字段（含 prev_hash 和 content_hash）。
"""
from dataclasses import dataclass, asdict
from typing import Dict, Any
import json


@dataclass(frozen=True)
class Event:
    """
    事件（不可变）。

    - event_type：事件类型
    - payload：事件载荷
    - timestamp：时间戳
    - prev_hash：前一个事件的 content_hash（哈希链）
    - content_hash：本事件的 content_hash（由 EventLog 赋值）
    """
    event_type: str
    payload: Dict[str, Any]
    timestamp: float
    prev_hash: str
    content_hash: str = ""

    # P1 作用域隔离：作用域以 payload 保留键 "_scope" 承载，而非 Event 顶层字段。
    # 原因：ChainVerifier.compute_hash 只覆盖 event_type/payload/timestamp/prev_hash，
    # 顶层新字段会脱离哈希链（可被篡改而不破坏链）。放进 payload 天然进哈希。
    _SCOPE_KEY = "_scope"
    SCOPE_FIELDS = ("session_id", "user_id", "tenant", "run_id")

    @property
    def scope(self) -> Dict[str, str]:
        """事件作用域（历史事件无此键时返回空 dict，向后兼容）。"""
        return dict(self.payload.get(self._SCOPE_KEY, {}) or {})

    def in_scope(self, scope: Dict[str, Any]) -> bool:
        """判断事件是否匹配给定作用域（子集匹配：只比较提供的字段）。"""
        if not scope:
            return True
        actual = self.scope
        return all(actual.get(k) == v for k, v in scope.items())

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Event":
        return cls(
            event_type=d["event_type"],
            payload=d["payload"],
            timestamp=d["timestamp"],
            prev_hash=d["prev_hash"],
            content_hash=d.get("content_hash", ""),
        )

    @classmethod
    def from_json(cls, s: str) -> "Event":
        return cls.from_dict(json.loads(s))
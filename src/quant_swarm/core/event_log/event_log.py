"""
EventLog（v3.1 修正⑥：append-only + 哈希链 + 并发安全）。
"""
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.event_log.event import Event
from core.event_log.chain_verifier import ChainVerifier
from core.event_log.query import EventQuery
from core.event_log.concurrency import EventLogLock


class EventLog:
    """不可变事件日志。"""

    def __init__(self, path: str = "events.jsonl"):
        self.path = Path(path)
        self.events: List[Event] = []
        self._last_hash = "GENESIS"
        self._last_timestamp = 0.0
        self._memory_lock = threading.Lock()

        if path != ":memory:" and self.path.exists():
            self._load()

    def _load(self) -> None:
        with open(self.path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    event = Event.from_json(line)
                    self.events.append(event)
                    self._last_hash = event.content_hash
                    self._last_timestamp = event.timestamp

    def append(self, event_type: str,
               payload: dict,
               scope: Optional[Dict[str, Any]] = None) -> Event:
        """追加事件。

        scope（session_id/user_id/tenant/run_id）写入 payload 保留键 _scope，
        因此天然进入 content_hash 哈希链，且与历史事件完全兼容。
        """
        if scope:
            payload = dict(payload)
            payload[Event._SCOPE_KEY] = {
                k: v for k, v in scope.items()
                if k in Event.SCOPE_FIELDS and v is not None
            }
        with EventLogLock(str(self.path), self._memory_lock) as f:
            timestamp = time.time()
            prev_hash = self._last_hash
            event = Event(
                event_type=event_type,
                payload=payload,
                timestamp=timestamp,
                prev_hash=prev_hash,
                content_hash="",
            )

            content_hash = ChainVerifier.compute_hash(event)
            object.__setattr__(event, "content_hash", content_hash)

            self.events.append(event)
            self._last_hash = content_hash
            self._last_timestamp = timestamp

            f.write(event.to_json() + "\n")
            f.flush()
            try:
                import os
                os.fsync(f.fileno())
            except (OSError, ImportError):
                pass

        return event

    def query(self, event_type: Optional[str] = None,
              start_time: Optional[float] = None,
              end_time: Optional[float] = None,
              filter: Optional[Dict[str, Any]] = None,
              scope: Optional[Dict[str, Any]] = None) -> List[Event]:
        """按类型/时间/payload/作用域查询（作用域为子集匹配）。"""
        with self._memory_lock:
            return EventQuery.query(
                self.events, event_type, start_time, end_time,
                filter, scope,
            )

    def query_latest(self, event_type: str) -> Optional[Event]:
        with self._memory_lock:
            return EventQuery.query_latest(self.events, event_type)

    def verify_chain(self) -> List[str]:
        with self._memory_lock:
            return ChainVerifier.verify(self.events)

    def verify_chain_from_file(self) -> List[str]:
        return ChainVerifier.verify_from_file(str(self.path))

    def size(self) -> int:
        with self._memory_lock:
            return len(self.events)

    def get_last_hash(self) -> str:
        with self._memory_lock:
            return self._last_hash

    def get_events(self) -> List[Event]:
        with self._memory_lock:
            return list(self.events)


GLOBAL_EVENT_LOG = EventLog()
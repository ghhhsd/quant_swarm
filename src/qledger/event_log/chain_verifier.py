"""
链完整性校验（v3.1 修正⑥：从第一条重放验证）。

v6.26 (P2)：统一入口 `verify_from_path()` 按文件魔数分派——项目已切 SQLite
唯一事实源，`SqliteEventLog` 落盘文件即使后缀是 `.jsonl` 也是 SQLite 二进制，
旧 `verify_from_file()` 按文本逐行读会 UnicodeDecodeError。分派规则：
- SQLite（魔数 `SQLite format 3\\x00`）→ 复用 `SqliteEventLog.verify_chain()`
  （只验 prev_hash / content_hash，不验 timestamp——timestamp 不进哈希链，
   SQLite 用 prev_id 作位置引用，timestamp 倒序是合法的，不能套 ChainVerifier
   的 timestamp 单调检查）；
- JSONL 文本 → 原 `verify_from_file()`（含 timestamp 单调检查，兼容旧备份格式）。
"""
import hashlib
import json
from pathlib import Path
from typing import List, Tuple

from qledger.event_log.event import Event

_SQLITE_MAGIC = b"SQLite format 3\x00"


class ChainVerifier:
    """链完整性校验器。"""

    @staticmethod
    def compute_hash(event: Event) -> str:
        payload = {
            "event_type": event.event_type,
            "payload": event.payload,
            "timestamp": event.timestamp,
            "prev_hash": event.prev_hash,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()

    @classmethod
    def verify(cls, events: List[Event]) -> List[str]:
        errors = []
        prev_content_hash = "GENESIS"
        prev_timestamp = 0.0

        for i, event in enumerate(events):
            if event.prev_hash != prev_content_hash:
                errors.append(
                    f"事件 {i} ({event.event_type}): "
                    f"prev_hash 不匹配（期望 {prev_content_hash[:12]}，"
                    f"实际 {event.prev_hash[:12]}）"
                )

            computed = cls.compute_hash(event)
            if event.content_hash != computed:
                errors.append(
                    f"事件 {i} ({event.event_type}): "
                    f"content_hash 不匹配（期望 {computed[:12]}，"
                    f"实际 {event.content_hash[:12]}）"
                )

            if event.timestamp < prev_timestamp:
                errors.append(
                    f"事件 {i} ({event.event_type}): "
                    f"timestamp 倒序"
                )

            prev_content_hash = event.content_hash
            prev_timestamp = event.timestamp

        return errors

    @classmethod
    def verify_from_file(cls, path: str) -> List[str]:
        """校验 JSONL 文本事件流（旧备份格式；含 timestamp 单调检查）。"""
        events = []
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    events.append(Event.from_json(line))
        return cls.verify(events)

    @staticmethod
    def is_sqlite(path: str) -> bool:
        """按文件魔数判断是否为 SQLite（不依赖后缀——工厂无视后缀）。"""
        with open(path, "rb") as f:
            return f.read(len(_SQLITE_MAGIC)) == _SQLITE_MAGIC

    @classmethod
    def verify_from_path(cls, path: str) -> Tuple[List[str], int]:
        """统一验链入口：按魔数分派 SQLite / JSONL，返回 (errors, 事件数)。

        SQLite 走 `SqliteEventLog.verify_chain()`（无 timestamp 检查）；JSONL
        走 `verify_from_file()`（含 timestamp 检查）。事件数按各自口径统计。
        """
        if cls.is_sqlite(path):
            from qledger.event_log.sqlite_event_log import SqliteEventLog
            log = SqliteEventLog(path)
            errors = log.verify_chain()
            return errors, log.size()

        errors = cls.verify_from_file(path)
        with open(path, "r", encoding="utf-8") as f:
            n = sum(1 for line in f if line.strip())
        return errors, n
"""SQLite 事实源（白纸设计 v2 地基层）。

把自研 JSONL 文件流换成 SQLite 事实源，核心纪律（v2 §2.1 / §4.1）：

- **链序 = 提交序**：`id INTEGER PRIMARY KEY AUTOINCREMENT` 派生 seq（派生量，
  不落盘、不进哈希）。验链只验 prev_hash / content_hash，**废弃 timestamp
  单调校验**——多写者下提交序 ≠ 时间序，timestamp 倒序是常态而非篡改。
- **多写者**：`BEGIN IMMEDIATE` 写事务内回读权威链尾定 prev_hash。SQLite
  写事务串行化即同步点，等价 v5.9「文件锁 + 锁内回读」，无需手工锁。
- **INSERT-only**：SQLite 无 GRANT，用基表触发器 `BEFORE UPDATE/DELETE`
  `RAISE(ABORT)` 拒绝篡改/删除。生产代码只经本类的 `append()` 写口。
- **三张表**：events（事实源 append-only）、decisions / scores（派生投影，
  带 event_ref 外键，可全量重放重建，非事实源）。

与既有 EventLog 的关系：这是**新组件**，不替换现有 EventLog（现 EventLog
仍有 100+ 调用方与 JSONL 分段落盘）。本类只承担「SQLite 事实源」这一件
白纸地基层的事，作为 v2 §7 阶段 ① 的最小可运行验证。
"""
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from quant_swarm.core.event_log.event import Event
from quant_swarm.core.event_log.chain_verifier import ChainVerifier

# 首条事件的 prev_hash 哨兵值（与既有 EventLog 的 "GENESIS" 一致）。
SENTINEL_GENESIS = "GENESIS"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type  TEXT NOT NULL,
    payload     TEXT NOT NULL,          -- JSON 序列化
    timestamp   REAL NOT NULL,
    prev_hash   TEXT NOT NULL,
    content_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decisions (
    decision_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    event_ref     INTEGER NOT NULL REFERENCES events(id),
    agent         TEXT,
    action        TEXT,
    constraints_hit TEXT               -- JSON 数组
);

CREATE TABLE IF NOT EXISTS scores (
    score_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    event_ref     INTEGER NOT NULL REFERENCES events(id),
    experiment_id TEXT NOT NULL,
    producer      TEXT NOT NULL,        -- 产分数者（进化/评估 Agent），非裁判
    value         REAL
);
"""

# INSERT-only 触发器：拒绝 UPDATE / DELETE（直连基表的越权路径）。
_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS events_no_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'append-only: events 禁止 UPDATE');
END;

CREATE TRIGGER IF NOT EXISTS events_no_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'append-only: events 禁止 DELETE');
END;
"""


class SqliteEventLog:
    """SQLite 事实源（append-only + 哈希链 + 多写者安全）。

    与 EventLog 相同的对外语义（append / query / verify_chain / size /
    get_events / get_last_hash），但底层换成 SQLite 三张表。
    """

    def __init__(self, path: str = "events.db"):
        self.path = Path(path)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.executescript(_SCHEMA)
        self._conn.executescript(_TRIGGERS)
        self._conn.commit()
        self.events: List[Event] = []  # 内存镜像（与 EventLog 兼容的查询面）

    # ------------------------------------------------------------------
    # 写路径：唯一写口
    # ------------------------------------------------------------------
    def append(self, event_type: str,
               payload: dict,
               scope: Optional[Dict[str, Any]] = None) -> Event:
        """追加事件。多写者安全：BEGIN IMMEDIATE 拿写锁后回读权威链尾。"""
        if scope:
            payload = dict(payload)
            payload[Event._SCOPE_KEY] = {
                k: v for k, v in scope.items()
                if k in Event.SCOPE_FIELDS and v is not None
            }

        # BEGIN IMMEDIATE：SQLite 写事务串行化 = 同步点。
        # 事务内回读权威链尾，等价 v5.9 锁内回读。
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT content_hash FROM events ORDER BY id DESC LIMIT 1"
            ).fetchone()
            prev_hash = row[0] if row else SENTINEL_GENESIS

            import time
            timestamp = time.time()
            event = Event(
                event_type=event_type,
                payload=payload,
                timestamp=timestamp,
                prev_hash=prev_hash,
                content_hash="",
            )
            content_hash = ChainVerifier.compute_hash(event)
            object.__setattr__(event, "content_hash", content_hash)

            conn.execute(
                "INSERT INTO events(event_type, payload, timestamp, prev_hash, content_hash) "
                "VALUES (?, ?, ?, ?, ?)",
                (event.event_type,
                 json.dumps(event.payload, ensure_ascii=False, sort_keys=True),
                 event.timestamp, event.prev_hash, event.content_hash),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        self.events.append(event)
        return event

    def last_insert_id(self) -> int:
        """返回最近一次 append 落库的 events.id（供派生表建外键用）。"""
        return self._conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    # ------------------------------------------------------------------
    # 读路径 / 验链
    # ------------------------------------------------------------------
    def _load_events(self) -> List[Event]:
        """从 DB 按 id 顺序加载事件（链序 = 提交序）。"""
        events = []
        rows = self._conn.execute(
            "SELECT event_type, payload, timestamp, prev_hash, content_hash "
            "FROM events ORDER BY id"
        ).fetchall()
        for event_type, payload_json, ts, prev, ch in rows:
            events.append(Event(
                event_type=event_type,
                payload=json.loads(payload_json),
                timestamp=ts,
                prev_hash=prev,
                content_hash=ch,
            ))
        return events

    def verify_chain(self) -> List[str]:
        """验链：只验 prev_hash / content_hash，不验 timestamp 单调。"""
        events = self._load_events()
        return _verify_chain_no_timestamp(events)

    def size(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM events").fetchone()
        return row[0]

    def get_events(self) -> List[Event]:
        return self._load_events()

    def get_last_hash(self) -> str:
        row = self._conn.execute(
            "SELECT content_hash FROM events ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row[0] if row else SENTINEL_GENESIS

    # ------------------------------------------------------------------
    # 派生表（decisions / scores）：可重建，非事实源
    # ------------------------------------------------------------------
    def record_decision(self, event_ref: int, agent: str, action: str,
                        constraints_hit: Optional[List[str]] = None) -> None:
        self._conn.execute(
            "INSERT INTO decisions(event_ref, agent, action, constraints_hit) "
            "VALUES (?, ?, ?, ?)",
            (event_ref, agent, action,
             json.dumps(constraints_hit or [])),
        )
        self._conn.commit()

    def record_score(self, event_ref: int, experiment_id: str,
                     producer: str, value: float) -> None:
        self._conn.execute(
            "INSERT INTO scores(event_ref, experiment_id, producer, value) "
            "VALUES (?, ?, ?, ?)",
            (event_ref, experiment_id, producer, value),
        )
        self._conn.commit()

    def _count(self, table: str) -> int:
        row = self._conn.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()
        return row[0]

    def _truncate_derived(self) -> None:
        """清空派生表（模拟「投影损坏即重建」），events 事实源不动。"""
        self._conn.execute("DELETE FROM decisions")
        self._conn.execute("DELETE FROM scores")
        self._conn.commit()


def _verify_chain_no_timestamp(events: List[Event]) -> List[str]:
    """验链（链序=提交序版）：只验 prev_hash / content_hash，不验 timestamp。"""
    errors = []
    prev_content_hash = SENTINEL_GENESIS

    for i, event in enumerate(events):
        if event.prev_hash != prev_content_hash:
            errors.append(
                f"事件 {i} ({event.event_type}): "
                f"prev_hash 不匹配（期望 {prev_content_hash[:12]}，"
                f"实际 {event.prev_hash[:12]}）"
            )
        computed = ChainVerifier.compute_hash(event)
        if event.content_hash != computed:
            errors.append(
                f"事件 {i} ({event.event_type}): "
                f"content_hash 不匹配（期望 {computed[:12]}，"
                f"实际 {event.content_hash[:12]}）"
            )
        prev_content_hash = event.content_hash

    return errors

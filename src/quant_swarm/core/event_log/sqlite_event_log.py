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

与既有 EventLog 的关系：这是**接口对齐的新组件**——对外提供与 EventLog
相同的语义（append / query / query_latest / verify_chain / size / get_events /
get_last_hash / create_checkpoint / restore_checkpoint / install_auto_checkpoint /
read_chain_head / type_index_stats / drop_type_index），复用同一套 Event 对象、
EventQuery 过滤逻辑、ChainVerifier 哈希、checkpoint 模块。底层换成 SQLite 三张表。
迁移策略（v2 §7 渐进路径）：接口对齐 → 等价证明 → 逐模块替换调用方。
"""
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from quant_swarm.core.event_log.event import Event
from quant_swarm.core.event_log.chain_verifier import ChainVerifier
from quant_swarm.core.event_log.query import EventQuery
from quant_swarm.core.event_log.checkpoint import (
    Checkpoint, CheckpointStore, CheckpointError,
    default_checkpoint_dir, verify_checkpoint, replay_from,
    AutoCheckpoint,
)
from quant_swarm.core.events import CHECKPOINT_CREATED, CHECKPOINT_REJECTED, CHECKPOINT_RESTORED

# 首条事件的 prev_hash 哨兵值（与既有 EventLog 的 "GENESIS" 一致）。
SENTINEL_GENESIS = "GENESIS"

# 初始化串行化锁：PRAGMA journal_mode=WAL 是文件级锁，不受 busy_timeout 保护。
# 多写者各自 SqliteEventLog(path) 并发初始化时，若两个线程同时首次切 WAL /
# executescript 建库，会竞争数据库文件锁抛 `database is locked`。用进程内锁把
# 同一进程内的初始化串行化（跨进程仍有 SQLite 自身锁兜底 + busy_timeout）。
_INIT_LOCK = threading.Lock()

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
        # 串行化初始化（见 _INIT_LOCK 注释）：WAL 切换/建库在进程内不并发，
        # 避免两个写者线程同时连库初始化时 `database is locked`。
        with _INIT_LOCK:
            self._conn = sqlite3.connect(
                str(self.path), check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            self._conn.executescript(_SCHEMA)
            self._conn.executescript(_TRIGGERS)
            self._conn.commit()
        # 内存镜像（与 EventLog 兼容的查询面）：从 DB 加载，保证 append/query
        # 语义与 EventLog 的 self.events 一致。链序=提交序（按 id）。
        self.events: List[Event] = self._load_events()
        self._memory_lock = threading.Lock()
        # 倒排索引（P2-1 对齐 EventLog）：event_type -> List[Event] 可丢弃加速结构。
        self._type_index: Dict[str, List[Event]] = {}
        self._type_index_hits = 0
        for e in self.events:
            self._type_index.setdefault(e.event_type, []).append(e)
        self._checkpoint_store: Optional[CheckpointStore] = None
        self._auto_checkpoint: Optional[AutoCheckpoint] = None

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
        # 增量维护倒排索引（与 EventLog 同源，append 后立即可查）。
        if self._type_index is None:
            self._ensure_type_index()
        self._type_index.setdefault(event.event_type, []).append(event)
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
    # 查询（对齐 EventLog.query 语义：五参 type/time/filter/scope）
    # ------------------------------------------------------------------
    def query(self, event_type: Optional[str] = None,
              start_time: Optional[float] = None,
              end_time: Optional[float] = None,
              filter: Optional[Dict[str, Any]] = None,
              scope: Optional[Dict[str, Any]] = None) -> List[Event]:
        """按类型/时间/payload/作用域查询（与 EventLog.query 逐条一致）。"""
        with self._memory_lock:
            if event_type is not None and self._type_index is not None:
                self._type_index_hits += 1
                candidates = self._type_index.get(event_type, [])
                return EventQuery.query(
                    candidates, None, start_time, end_time, filter, scope,
                )
            return EventQuery.query(
                self.events, event_type, start_time, end_time, filter, scope,
            )

    def query_latest(self, event_type: str) -> Optional[Event]:
        with self._memory_lock:
            if self._type_index is not None:
                candidates = self._type_index.get(event_type)
                if candidates is not None:
                    return candidates[-1] if candidates else None
            return EventQuery.query_latest(self.events, event_type)

    def verify_chain_from_file(self) -> List[str]:
        """验链别名（对齐 EventLog.verify_chain_from_file：SQLite 无文件，
        直接返回内存验链结果）。"""
        return self.verify_chain()

    # ------------------------------------------------------------------
    # P2-1 倒排索引（对齐 EventLog 的可丢弃加速结构语义）
    # ------------------------------------------------------------------
    def type_index_stats(self) -> Dict[str, Any]:
        with self._memory_lock:
            return {
                "hits": self._type_index_hits,
                "indexed_types": len(self._type_index) if self._type_index else 0,
            }

    def drop_type_index(self) -> None:
        with self._memory_lock:
            self._type_index = None

    def _ensure_type_index(self) -> None:
        if self._type_index is not None:
            return
        idx: Dict[str, List[Event]] = {}
        for e in self.events:
            idx.setdefault(e.event_type, []).append(e)
        self._type_index = idx

    # ------------------------------------------------------------------
    # 链头（对齐 EventLog.read_chain_head：SQLite 下链头即内存链尾，
    # 非事实源、可丢弃）
    # ------------------------------------------------------------------
    def read_chain_head(self) -> Optional[Dict[str, Any]]:
        """返回链头快照（可丢弃加速结构）。SQLite 下无独立链头文件，
        由内存镜像 + last_insert_id 派生，损坏/为空不影响事实源。"""
        with self._memory_lock:
            return {
                "max_committed_seq": len(self.events),
                "latest_event_hash": self.get_last_hash(),
                "n_segments": 1,
            }

    # ------------------------------------------------------------------
    # 检查点（对齐 EventLog：复用 checkpoint 模块同一套语义）
    # ------------------------------------------------------------------
    @property
    def checkpoint_store(self) -> CheckpointStore:
        if self._checkpoint_store is None:
            self._checkpoint_store = CheckpointStore(
                default_checkpoint_dir(str(self.path)))
        return self._checkpoint_store

    def install_auto_checkpoint(
        self,
        projections: Dict[str, Any],
        interval: int = 100_000,
        keep: int = 3,
        prefix: str = "auto",
    ) -> AutoCheckpoint:
        self._auto_checkpoint = AutoCheckpoint(
            event_log=self,
            projections=projections,
            interval=interval,
            keep=keep,
            prefix=prefix,
        )
        return self._auto_checkpoint

    def create_checkpoint(self, name: str,
                          projections: Dict[str, Any]) -> Checkpoint:
        with self._memory_lock:
            errors = self.verify_chain()
            if errors:
                raise CheckpointError(f"哈希链损坏，拒绝写检查点: {errors[:2]}")
            tail_hash = self.get_last_hash()
            cp = Checkpoint(
                version=1,
                last_seq=len(self.events),
                last_hash=tail_hash,
                created_at=__import__("time").time(),
                projections={
                    key: projection.export_state()
                    for key, projection in projections.items()
                },
                source_path=str(self.path),
            )
            self.checkpoint_store.save(name, cp)
        self.append(CHECKPOINT_CREATED, {
            "name": name,
            "last_seq": cp.last_seq,
            "last_hash": cp.last_hash,
            "projections": sorted(projections),
        })
        return cp

    def restore_checkpoint(self, name: str,
                           projections: Dict[str, Any]) -> Checkpoint:
        try:
            cp = self.checkpoint_store.load(name)
            with self._memory_lock:
                events = list(self.events)
                verify_checkpoint(cp, events)
                replayed = replay_from(cp, events, projections)
        except CheckpointError as e:
            self.append(CHECKPOINT_REJECTED, {
                "name": name, "error": str(e),
            })
            raise
        self.append(CHECKPOINT_RESTORED, {
            "name": name,
            "last_seq": cp.last_seq,
            "replayed_events": replayed,
            "projections": sorted(projections),
        })
        return cp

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

    def record_anchored_score(self, event_ref: int,
                              anchor, producer: str, value: float) -> None:
        """按实验锚点落分（v2 §2.3）：experiment_id 由锚点派生，非手填字符串。

        与 `record_score`（收裸 experiment_id 字符串，向后兼容）的区别：
        这里接受 `ExperimentAnchor` 对象，`experiment_id` 只能从锚点派生，
        「无锚点分数」在类型层就写不进来——这正是 §2.3「任何分数不带该键即拒收」
        的落点（配套 `experiment_anchor.AnchoredScore` 的构造即拒收）。
        """
        self.record_score(
            event_ref=event_ref,
            experiment_id=anchor.experiment_id,
            producer=producer,
            value=value,
        )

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


# 全局 SQLite 事实源单例（对应 EventLog 的 GLOBAL_EVENT_LOG）。
# 默认落盘 events.db（SQLite 三表），供新代码/迁移后代码使用。
# 与 GLOBAL_EVENT_LOG（events.jsonl）并存，二者互不替换——迁移策略
# v2 §7 第 3 步「只新增不替换」：现有 EventLog 单例与其 90+ 调用方
# 保持不变，本单例作为 SQLite 后端的独立入口。
GLOBAL_SQLITE_EVENT_LOG = SqliteEventLog("events.db")


class LazySqliteEventLog:
    """惰性 SQLite 事实源单例（v2 §7 第 3b 步替换 GLOBAL_EVENT_LOG）。

    与模块级 `SqliteEventLog("events.db")` 的区别：本类**首次访问才实例化**
    底层的 SqliteEventLog，从而避免「import 即建库」的副作用——即 import
    `quant_swarm.core.event_log` 这个包时，不会在当前工作目录立即创建
    `events.db` 文件（GLOBAL_SQLITE_EVENT_LOG 是立即实例化，会建库）。

    `__getattr__` 把一切属性访问（append/query/size/verify_chain/...）委托给
    惰性实例化的 SqliteEventLog，对调用方完全透明。
    """

    def __init__(self, path: str = "events.db"):
        self._path = path
        self._instance: Optional[SqliteEventLog] = None
        self._lock = threading.Lock()

    def _get(self) -> SqliteEventLog:
        if self._instance is None:
            with self._lock:
                if self._instance is None:
                    self._instance = SqliteEventLog(self._path)
        return self._instance

    def __getattr__(self, name: str):
        return getattr(self._get(), name)

    def __repr__(self) -> str:
        return f"<LazySqliteEventLog path={self._path} instantiated={self._instance is not None}>"

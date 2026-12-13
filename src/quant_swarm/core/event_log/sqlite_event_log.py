"""SQLite 事实源（白纸设计 v2 地基层）。

把自研 JSONL 文件流换成 SQLite 事实源，核心纪律（v2 §2.1 / §4.1）：

- **链序 = 提交序**：`id INTEGER PRIMARY KEY AUTOINCREMENT` 派生 seq（派生量，
  不落盘、不进哈希）。验链只验 prev_hash / content_hash，**废弃 timestamp
  单调校验**——多写者下提交序 ≠ 时间序，timestamp 倒序是常态而非篡改。
- **多写者**：`BEGIN IMMEDIATE` 写事务内回读权威链尾定 prev_hash。SQLite
  写事务串行化即同步点，等价 v5.9「文件锁 + 锁内回读」，跨连接/跨进程无需
  手工锁；同一实例被多线程共用一条连接时，另由进程内写锁串行化。
- **INSERT-only**：SQLite 无 GRANT，用 `events_view` + `INSTEAD OF` 触发器
  （生产写口走视图）与基表触发器 `BEFORE UPDATE/DELETE` `RAISE(ABORT)`
  双重拒绝篡改/删除。生产代码只经本类的 `append()` 写口。
- **引用完整性**：`prev_id INTEGER REFERENCES events(id)` 指向上一条已提交
  事件。`prev_id` 是引擎层位置引用，**不参与** content_hash（位置/事实分离）。
- **四张表**：events（事实源 append-only）、decisions / scores（派生投影，
  带 event_ref 外键，可全量重放重建，非事实源）、trials（N 的受限写口表，
  只经 `TrialRecorder` 写入）。

白纸化后：本类是**唯一生产事实源**，生产组件直接依赖本类（无协议层、
无缺参哨兵、无全局单例）。对外方法面为 append / query / query_latest /
verify_chain / size / get_events / get_last_hash / create_checkpoint /
restore_checkpoint / install_auto_checkpoint / read_chain_head /
type_index_stats / drop_type_index，复用同一套 Event 对象、EventQuery 过滤
逻辑、ChainVerifier 哈希、checkpoint 模块。事件日志实例由组合根显式创建并注入。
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
    prev_id     INTEGER REFERENCES events(id),  -- 位置引用，不进 content_hash
    prev_hash   TEXT NOT NULL,
    content_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decisions (
    decision_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    event_ref     INTEGER NOT NULL REFERENCES events(id),
    agent         TEXT,
    action        TEXT,
    input_snapshot TEXT,                -- JSON：agent 当时的输入快照
    constraints_hit TEXT,               -- JSON 数组
    score_id      INTEGER REFERENCES scores(score_id),
    referee       TEXT,                 -- 裁判角色（判定行）
    verdict       TEXT                  -- 判定结论（admitted/rejected + reason）
);

CREATE TABLE IF NOT EXISTS scores (
    score_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    event_ref     INTEGER NOT NULL REFERENCES events(id),
    experiment_id TEXT NOT NULL,
    producer      TEXT NOT NULL,        -- 产分数者（进化/评估 Agent），非裁判
    n             INTEGER NOT NULL DEFAULT 0,
    value         REAL
);

CREATE TABLE IF NOT EXISTS trials (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_ref       INTEGER REFERENCES events(id),
    batch_id        TEXT NOT NULL,
    hid             TEXT NOT NULL,
    screening_level TEXT NOT NULL,
    mode            TEXT NOT NULL,
    counted_in_n    INTEGER NOT NULL,
    effective_n     REAL NOT NULL,
    narrative_hash  TEXT,
    policy_hash     TEXT,
    cluster_id      TEXT,
    provenance      TEXT,
    timestamp       REAL
);

-- Q81 第 3 步 → 事件 Effect 唯一索引（设计稿 §3.5 / Q74 greenfield 一次到位）。
-- 表达式 partial 索引直接对 payload 内 _effect.effect_key 建唯一约束：
--   * 只索引 primary 事件（_effect.replayed=0/absent）；replay 审计事件
--     （EFFECT_REPLAYED，replayed=1）复用同一键，不进索引——否则命中读回
--     路径会被自己写下的审计事件阻断。
--   * 无 _effect 的历史/普通事件 json_extract 得 NULL，SQLite 唯一索引允许
--     多个 NULL，不受影响（零行为变更）。
--   * effect_key 本身内容寻址已含 run_id（Q56），单列唯一即 per-run 隔离。
-- DB 索引是最后防线（并发/直接写库）；append 事务内另有预检抛项目异常
-- DuplicateEffectError（Q77 硬失败）。
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_effect_primary
ON events(json_extract(payload, '$._effect.effect_key'))
WHERE json_extract(payload, '$._effect.replayed') = 0;
"""

# INSERT-only：生产写口只暴露视图，INSTEAD OF INSERT 转发到基表；
# UPDATE/DELETE 在视图层与基表层双重拒绝。单调性由写事务内的
# 「回读权威链尾 + AUTOINCREMENT」保证，不另设 MAX(id) 触发器。
_TRIGGERS = """
CREATE VIEW IF NOT EXISTS events_view AS
SELECT id, event_type, payload, timestamp, prev_id, prev_hash, content_hash
FROM events;

CREATE TRIGGER IF NOT EXISTS events_view_insert
INSTEAD OF INSERT ON events_view
BEGIN
    INSERT INTO events(event_type, payload, timestamp, prev_id,
                       prev_hash, content_hash)
    VALUES (NEW.event_type, NEW.payload, NEW.timestamp, NEW.prev_id,
            NEW.prev_hash, NEW.content_hash);
END;

CREATE TRIGGER IF NOT EXISTS events_view_no_update
INSTEAD OF UPDATE ON events_view
BEGIN
    SELECT RAISE(ABORT, 'append-only: events_view 禁止 UPDATE');
END;

CREATE TRIGGER IF NOT EXISTS events_view_no_delete
INSTEAD OF DELETE ON events_view
BEGIN
    SELECT RAISE(ABORT, 'append-only: events_view 禁止 DELETE');
END;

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

# 增量迁移：老库缺列时补齐，再回填 prev_id（必须在触发器安装之前）。
_MIGRATIONS = (
    ("events", "prev_id", "INTEGER REFERENCES events(id)"),
    ("decisions", "input_snapshot", "TEXT"),
    ("decisions", "score_id", "INTEGER"),
    ("decisions", "referee", "TEXT"),
    ("decisions", "verdict", "TEXT"),
    ("scores", "n", "INTEGER NOT NULL DEFAULT 0"),
)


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
            self._migrate_schema()
            self._conn.executescript(_TRIGGERS)
            self._conn.commit()
        # 内存镜像（与 EventLog 兼容的查询面）：从 DB 加载，保证 append/query
        # 语义与 EventLog 的 self.events 一致。链序=提交序（按 id）。
        self.events: List[Event] = self._load_events()
        self._memory_lock = threading.Lock()
        # 写锁：跨连接/跨进程由 SQLite 写事务串行化，但**同一连接被多线程共用**
        # 时 BEGIN IMMEDIATE/COMMIT 会交错，故同实例内再串行化一次。
        self._write_lock = threading.Lock()
        # 倒排索引（P2-1 对齐 EventLog）：event_type -> List[Event] 可丢弃加速结构。
        self._type_index: Dict[str, List[Event]] = {}
        self._type_index_hits = 0
        for e in self.events:
            self._type_index.setdefault(e.event_type, []).append(e)
        self._checkpoint_store: Optional[CheckpointStore] = None
        self._auto_checkpoint: Optional[AutoCheckpoint] = None
        self._last_inserted_id: Optional[int] = None

    def _migrate_schema(self) -> None:
        """老库增量补列：在触发器安装前补列并回填 prev_id。

        `CREATE TABLE IF NOT EXISTS` 不会给已存在的表加列，因此这里按
        `_MIGRATIONS` 逐列检查。prev_id 回填取该行之前已提交的最大 id，
        与 append 的「回读权威链尾」一致；回填不改 content_hash（位置
        不进哈希）。
        """
        for table, column, definition in _MIGRATIONS:
            cols = {row[1] for row in self._conn.execute(
                f"PRAGMA table_info({table})"
            )}
            if column in cols:
                continue
            self._conn.execute(
                f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            if table == "events" and column == "prev_id":
                self._conn.execute(
                    "UPDATE events SET prev_id = ("
                    "  SELECT e2.id FROM events e2"
                    "  WHERE e2.id < events.id ORDER BY e2.id DESC LIMIT 1"
                    ") WHERE prev_id IS NULL"
                )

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
        with self._write_lock:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT id, content_hash FROM events ORDER BY id DESC LIMIT 1"
                ).fetchone()
                prev_id = row[0] if row else None
                prev_hash = row[1] if row else SENTINEL_GENESIS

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

                # Q81 事件唯一索引：primary Effect 同键预检（Q77 硬失败）。
                # 事务内回读（BEGIN IMMEDIATE 已串行化），抛项目自定义异常而非
                # 裸 sqlite3.IntegrityError；DB 部分唯一索引兜底并发/直写。
                # 延迟 import：core.effect 顶层会经 trial_replay 回到 event_log，
                # 顶层 import 会循环。
                eff = payload.get("_effect")
                if isinstance(eff, dict) and not eff.get("replayed"):
                    primary_key = eff.get("effect_key")
                    if isinstance(primary_key, str) and primary_key:
                        dup = conn.execute(
                            "SELECT 1 FROM events WHERE "
                            "json_extract(payload, '$._effect.effect_key') = ? "
                            "AND json_extract(payload, '$._effect.replayed') = 0 "
                            "LIMIT 1", (primary_key,),
                        ).fetchone()
                        if dup is not None:
                            from quant_swarm.core.effect.state import (
                                DuplicateEffectError,
                            )
                            raise DuplicateEffectError(
                                f"append 拒绝重复 primary Effect: "
                                f"effect_key={primary_key}, "
                                f"event_type={event_type}（Q77 硬失败）"
                            )

                # 生产写口只经视图；INSTEAD OF INSERT 触发器转发到基表。
                conn.execute(
                    "INSERT INTO events_view(event_type, payload, timestamp, "
                    "prev_id, prev_hash, content_hash) VALUES (?, ?, ?, ?, ?, ?)",
                    (event.event_type,
                     json.dumps(event.payload, ensure_ascii=False, sort_keys=True),
                     event.timestamp, prev_id, event.prev_hash, event.content_hash),
                )
                # 不在触发器完成后依赖 last_insert_rowid()（触发器内插入会把
                # 它改回触发前的值），在写事务内直接回读本事务刚提交的行 id。
                self._last_inserted_id = conn.execute(
                    "SELECT id FROM events ORDER BY id DESC LIMIT 1"
                ).fetchone()[0]
                conn.commit()
            except Exception:
                conn.rollback()
                raise

            with self._memory_lock:
                self.events.append(event)
                # 增量维护倒排索引（与 EventLog 同源，append 后立即可查）。
                if self._type_index is None:
                    self._ensure_type_index()
                self._type_index.setdefault(event.event_type, []).append(event)

        # 自动检查点（可选，默认关闭）：事件数跨过阈值才落盘 + 回收旧快照。
        # 检查点失败不阻断事件写入（它是可丢弃的加速结构）。
        if self._auto_checkpoint is not None:
            try:
                self._auto_checkpoint.maybe_checkpoint()
            except CheckpointError:
                pass
        return event

    def last_insert_id(self) -> int:
        """返回本实例最近一次 append 落库的 events.id（供派生表建外键用）。

        不读 `last_insert_rowid()`：INSERT 经 INSTEAD OF 触发器转发到基表，
        触发器结束后该值会回退；append 已在写事务内回读并缓存真实 id。
        """
        if self._last_inserted_id is not None:
            return self._last_inserted_id
        row = self._conn.execute(
            "SELECT id FROM events ORDER BY id DESC LIMIT 1").fetchone()
        return row[0] if row else 0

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
                        constraints_hit: Optional[List[str]] = None,
                        *, input_snapshot: Optional[Dict[str, Any]] = None,
                        score_id: Optional[int] = None,
                        referee: Optional[str] = None,
                        verdict: Optional[str] = None) -> None:
        """写决策投影行。裁判判定是一类 decision（带 score_id/referee/verdict）。"""
        with self._write_lock:
            self._conn.execute(
                "INSERT INTO decisions(event_ref, agent, action, "
                "input_snapshot, constraints_hit, score_id, referee, verdict) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (event_ref, agent, action,
                 json.dumps(input_snapshot, ensure_ascii=False, sort_keys=True)
                 if input_snapshot is not None else None,
                 json.dumps(constraints_hit or []), score_id, referee, verdict),
            )
            self._conn.commit()

    def record_score(self, event_ref: int, experiment_id: str,
                     producer: str, value: float, *, n: int = 0) -> None:
        """写分数投影行。N 由系统传入，不接受 producer 自报。"""
        with self._write_lock:
            self._conn.execute(
                "INSERT INTO scores(event_ref, experiment_id, producer, n, value) "
                "VALUES (?, ?, ?, ?, ?)",
                (event_ref, experiment_id, producer, int(n), value),
            )
            self._conn.commit()

    def record_anchored_score(self, event_ref: int,
                              anchor, producer: str, value: float,
                              *, n: int = 0) -> None:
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
            n=n,
        )

    def _count(self, table: str) -> int:
        row = self._conn.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()
        return row[0]

    def _truncate_derived(self) -> None:
        """清空派生表（模拟「投影损坏即重建」），events 事实源不动。"""
        with self._write_lock:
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


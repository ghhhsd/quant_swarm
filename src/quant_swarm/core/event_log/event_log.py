"""
EventLog（v3.1 修正⑥：append-only + 哈希链 + 并发安全）。
"""
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from quant_swarm.core.event_log.event import Event
from quant_swarm.core.event_log.chain_verifier import ChainVerifier
from quant_swarm.core.event_log.query import EventQuery
from quant_swarm.core.event_log.concurrency import EventLogLock
from quant_swarm.core.event_log.checkpoint import (
    Checkpoint, CheckpointStore, CheckpointError,
    default_checkpoint_dir, verify_checkpoint, replay_from,
    AutoCheckpoint,
)
from quant_swarm.core.events import CHECKPOINT_CREATED, CHECKPOINT_REJECTED, CHECKPOINT_RESTORED


class EventLog:
    """不可变事件日志。"""

    def __init__(self, path: str = "events.jsonl"):
        self.path = Path(path)
        self.events: List[Event] = []
        self._last_hash = "GENESIS"
        self._last_timestamp = 0.0
        self._memory_lock = threading.Lock()
        self._checkpoint_store: Optional[CheckpointStore] = None
        self._auto_checkpoint: Optional[AutoCheckpoint] = None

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

    @staticmethod
    def _authoritative_tail_hash(f) -> str:
        """在持有写锁时回读事件文件尾部，取得权威链尾哈希。

        v5.9 G2：不能用实例内存里的 _last_hash 作 prev_hash——
        多个 EventLog 实例/进程共写同一文件时，各自内存链尾不同，
        直接用会导致哈希链分叉。文件锁保证回读与写入是同一临界区。
        """
        try:
            stream = getattr(f, "buffer", f)  # 文本层的 seek 会落在多字节字符中间
            stream.seek(0, os.SEEK_END)
            end = stream.tell()
            if end == 0:
                return "GENESIS"
            start = max(0, end - 16384)
            stream.seek(start)
            raw = stream.read()
            text = (raw.decode("utf-8", errors="ignore")
                    if isinstance(raw, bytes) else raw)
            lines = [ln for ln in text.splitlines() if ln.strip()]
            if not lines:
                return "GENESIS"
            # v5.9 修复：seek(start) 可能落在某一行中间，导致 lines[0] 是
            # 半截 JSON。当读取窗口内只有一行超长事件时，lines[-1] 也可能是
            # 被截断的半行。从尾部向前找第一条能完整解析且带 content_hash
            # 的行，跳过任何被截断的片段。
            for line in reversed(lines):
                try:
                    obj = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(obj, dict) and "content_hash" in obj:
                    return obj["content_hash"]
            return "GENESIS"
        except (OSError, ValueError) as e:
            raise RuntimeError(f"无法读取事件流权威链尾: {e}") from e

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
            # v5.9 G2：序列化点 = 进程内锁 + 文件锁；链尾以文件为准。
            prev_hash = (self._last_hash if str(self.path) == ":memory:"
                         else self._authoritative_tail_hash(f))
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
                os.fsync(f.fileno())
            except OSError:
                pass

        # 自动检查点（可选，默认关闭）：事件数跨过阈值才落盘 + 回收旧快照。
        # 在锁外触发，避免把检查点落盘放进文件锁临界区。
        if self._auto_checkpoint is not None:
            try:
                self._auto_checkpoint.maybe_checkpoint()
            except CheckpointError:
                # 检查点失败不阻断事件写入（它是可丢弃的加速结构）。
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

    # ------------------------------------------------------------------
    # v5.8 P1：检查点与增量投影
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
        """安装自动检查点调度器（append 时惰性触发 + 旧快照回收）。

        返回 AutoCheckpoint 供调用方手动 maybe_checkpoint()/reset()。
        重复调用会替换旧的调度器。interval 为相邻两次检查点之间的最小
        事件增量；keep 为检查点目录最多保留的检查点数量。
        """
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
        """写入检查点：绑定当前事件总数与链尾哈希，并留审计事件。"""
        with self._memory_lock:
            errors = ChainVerifier.verify(self.events)
            if errors:
                raise CheckpointError(f"哈希链损坏，拒绝写检查点: {errors[:2]}")
            if str(self.path) == ":memory:":
                tail_hash = self._last_hash
            elif not self.path.exists():
                # 事件文件尚未创建（空事件流）：权威链尾即 GENESIS。
                tail_hash = self._last_hash
            else:
                with open(self.path, "r", encoding="utf-8") as f:
                    tail_hash = self._authoritative_tail_hash(f)
            cp = Checkpoint(
                version=1,
                last_seq=len(self.events),
                last_hash=tail_hash,
                created_at=time.time(),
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
        """校验并恢复检查点，然后只增量回放后续事件。

        任何对账失败都写 checkpoint_rejected 并抛 CheckpointError；
        调用方可退化为 projection.rebuild() 全量重放。
        """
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


GLOBAL_EVENT_LOG = EventLog()
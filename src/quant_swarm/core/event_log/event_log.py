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

    def __init__(self, path: str = "events.jsonl",
                 segment_size: Optional[int] = None):
        self.path = Path(path)
        self.events: List[Event] = []
        self._last_hash = "GENESIS"
        self._last_timestamp = 0.0
        self._memory_lock = threading.Lock()
        # P2-1 事件索引：event_type -> List[Event] 的内存倒排索引。
        # 它是 L2 派生层（可丢弃加速结构）：不落盘、不进 content_hash、
        # 损坏即重建。唯一写入点是 append（与事件流同源），因此不存在
        # 「索引落后于事实源」的中间态。query 按类型命中索引后，剩余
        # filter/scope/时间在候选子集内线性过滤，使按类型查询从
        # O(总事件数) 降到 O(该类型事件数)，不随总量线性变慢。
        self._type_index: Dict[str, List[Event]] = {}
        self._type_index_hits = 0
        self._checkpoint_store: Optional[CheckpointStore] = None
        self._auto_checkpoint: Optional[AutoCheckpoint] = None
        # 方案 B 阶段 2：干净切段。segment_size=None 表示单文件模式
        # （默认，向后兼容 100+ 调用方）；非 None 表示分段模式，数据
        # 写入 segment_{start:08d}_{end:08d}.jsonl，self.path 退化为
        # "事件流目录锚点 + 锁锚点"，不再承载事件数据。
        # seq 不落盘：段内事件用 Event.to_json()（无 seq），序号由
        # 段文件名 + 段内行序派生。
        self._segment_size = segment_size
        self._segment_mode = (
            segment_size is not None and path != ":memory:"
        )
        # 链头缓存（可丢弃加速结构，非事实源）：记录权威链尾与段元信息，
        # 仅加速冷启动/验链位点定位。读取绝不依赖它，损坏即重建。
        self._chain_head_path = (
            self.path.parent / "_chain_head.json"
            if path != ":memory:" else None
        )

        # 加载条件：分段模式下存在 segment_*.jsonl 即加载；单文件模式下
        # self.path 存在即加载。
        should_load = (
            self._segment_mode
            and bool(self._sorted_segment_files())
        ) or (
            not self._segment_mode
            and self.path.exists()
        )
        if path != ":memory:" and should_load:
            self._load()

    def _load(self) -> None:
        """加载事件。分段模式下扫描 segment_*.jsonl（按段序号+行序拼接），
        单文件模式下读 self.path。"""
        if self._segment_mode:
            for seg in self._sorted_segment_files():
                self._load_lines(seg)
        elif self.path.exists():
            self._load_lines(self.path)

    def _load_lines(self, file_path: Path) -> None:
        with open(file_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    event = Event.from_json(line)
                    self.events.append(event)
                    self._last_hash = event.content_hash
                    self._last_timestamp = event.timestamp
                    # 重载时同步重建倒排索引（索引是派生层，从事实源重建）。
                    self._type_index.setdefault(event.event_type, []).append(event)

    def _sorted_segment_files(self) -> List[Path]:
        """返回按段序号排序的段文件列表。"""
        segments = list(self.path.parent.glob("segment_*.jsonl"))

        def _start_key(p: Path) -> int:
            try:
                parts = p.stem.split("_")
                return int(parts[1])
            except (IndexError, ValueError):
                return -1

        return sorted(segments, key=_start_key)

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

        # 锁路径：单文件模式锁数据文件本身；分段模式锁独立锁文件，
        # 避免在"不产生 events.jsonl"的前提下仍保证同一事件流的写互斥。
        lock_path = self.path if not self._segment_mode else self._lock_path()

        with EventLogLock(str(lock_path), self._memory_lock) as f:
            timestamp = time.time()
            if self._segment_mode:
                # 分段模式：prev_hash 取内存链尾（与 SegmentLog 一致的
                # 单写者语义）。_load 已把 _last_hash 设为整条链的最后一条
                # content_hash；新段/续段都延续它，保证跨段哈希链连续。
                #
                # ⚠️ 已知缺口（当前未暴露，接入生产前必须修复）：
                # 这里隐含「单进程单实例单写者」假设。一旦多进程/多实例
                # 共写同一份分段事件流，各自内存 _last_hash 都从自己加载
                # 时的链尾开始、互不知晓对方 append，会写出 prev_hash 相同
                # 的两条事件 → 哈希链分叉。这正是 v5.9 G2（见下方单文件
                # 分支注释）早已裁定的「内存链尾在多实例下不可信」。
                # 当前切段模式无生产调用方、无多进程共写，故可接受；接入
                # 生产（归档/冷段阶段）前，必须改为在锁内回读磁盘尾部，
                # 复用单文件模式的 _authoritative_tail_hash 思路。
                target = self._active_segment_file()
                prev_hash = self._last_hash
            else:
                target = self.path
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
            # 增量维护倒排索引（与事件流同源，append 后立即可查）。
            # 若索引曾被丢弃（None），先全量重建再追加，保证同源一致。
            if self._type_index is None:
                self._ensure_type_index()
            self._type_index.setdefault(event.event_type, []).append(event)

            # 分段模式：追加写热段文件（新建段则用 w 模式创建）。
            if self._segment_mode:
                mode = "a" if target.exists() else "w"
                with open(target, mode, encoding="utf-8") as seg_f:
                    seg_f.write(event.to_json() + "\n")
                    seg_f.flush()
                    try:
                        os.fsync(seg_f.fileno())
                    except OSError:
                        pass
            else:
                f.write(event.to_json() + "\n")
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass

        # 链头缓存惰性更新（可丢弃加速结构）：在锁外写，失败静默忽略，
        # 绝不阻断事件流。
        self._write_chain_head()

        # 自动检查点（可选，默认关闭）：事件数跨过阈值才落盘 + 回收旧快照。
        # 在锁外触发，避免把检查点落盘放进文件锁临界区。
        if self._auto_checkpoint is not None:
            try:
                self._auto_checkpoint.maybe_checkpoint()
            except CheckpointError:
                # 检查点失败不阻断事件写入（它是可丢弃的加速结构）。
                pass

        return event

    # ------------------------------------------------------------------
    # 分段（方案 B 阶段 2）：锁锚点、热段定位、尾部回读
    # ------------------------------------------------------------------
    def _lock_path(self) -> Path:
        """分段模式的独立锁文件路径（锁锚点，不承载事件数据）。"""
        return self.path.parent / ".event_log.lock"

    def _active_segment_file(self) -> Path:
        """定位当前热段文件。无段则新建第 1 段；末段满则开新段。"""
        segments = self._sorted_segment_files()
        if not segments:
            # 第一个段：序号从 1 开始（派生值，非落盘字段）。
            return self.path.parent / (
                f"segment_{1:08d}_{self._segment_size:08d}.jsonl"
            )
        last = segments[-1]
        # 统计末段已写事件数，判断是否已满。
        count = sum(
            1 for line in last.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
        if count >= self._segment_size:
            parts = last.stem.split("_")
            end_seq = int(parts[2])
            start = end_seq + 1
            return self.path.parent / (
                f"segment_{start:08d}_{start + self._segment_size - 1:08d}.jsonl"
            )
        return last

    def query(self, event_type: Optional[str] = None,
              start_time: Optional[float] = None,
              end_time: Optional[float] = None,
              filter: Optional[Dict[str, Any]] = None,
              scope: Optional[Dict[str, Any]] = None) -> List[Event]:
        """按类型/时间/payload/作用域查询（作用域为子集匹配）。

        P2-1：event_type 非空时命中内存倒排索引（O(1) 取候选子集），
        剩余 filter/scope/时间在候选子集内线性过滤，避免全量线性扫描。
        索引是派生层，命中与否不改变查询语义（与全量扫描结果逐条一致）。
        """
        with self._memory_lock:
            if event_type is not None and self._type_index is not None:
                self._type_index_hits += 1
                candidates = self._type_index.get(event_type, [])
                return EventQuery.query(
                    candidates, None, start_time, end_time, filter, scope,
                )
            # 索引被丢弃（None）或无类型参数时，回退全量线性扫描——结果不变。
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
    # P2-1 事件索引（可丢弃加速结构）
    # ------------------------------------------------------------------
    def type_index_stats(self) -> Dict[str, Any]:
        """返回索引命中计数（诊断用，证明索引确实被使用而非静默退化）。"""
        with self._memory_lock:
            return {
                "hits": self._type_index_hits,
                "indexed_types": len(self._type_index) if self._type_index else 0,
            }

    def drop_type_index(self) -> None:
        """丢弃内存倒排索引（模拟"索引损坏即重建"）。

        索引是 L2 派生层，置 None 后查询回退为全量线性扫描，但结果与
        命中索引时逐条一致——这验证索引是纯加速结构、非事实源。
        下一次 append 会重新增量建索引。
        """
        with self._memory_lock:
            self._type_index = None

    def _ensure_type_index(self) -> None:
        """索引被丢弃后，从事实源全量重建（派生层可随时重建）。"""
        if self._type_index is not None:
            return
        idx: Dict[str, List[Event]] = {}
        for e in self.events:
            idx.setdefault(e.event_type, []).append(e)
        self._type_index = idx

    # ------------------------------------------------------------------
    # 链头缓存（方案 B 阶段 1：可丢弃加速结构，非事实源）
    # ------------------------------------------------------------------
    def _chain_head_dict(self) -> Dict[str, Any]:
        """构造链头字典。分段模式反映真实段名与段数；单文件模式指向单文件。"""
        if self._segment_mode:
            segments = self._sorted_segment_files()
            latest_segment = segments[-1].name if segments else ""
            n_segments = len(segments)
        else:
            latest_segment = self.path.name
            n_segments = 1
        return {
            "max_committed_seq": len(self.events),
            "latest_segment": latest_segment,
            "latest_event_hash": self._last_hash,
            "n_segments": n_segments,
            "updated_at": time.time(),
        }

    def _write_chain_head(self) -> None:
        """惰性写链头缓存（原子写）。失败/损坏静默忽略，绝不阻断事件流。"""
        if self._chain_head_path is None:
            return
        try:
            tmp_path = self._chain_head_path.with_suffix(".tmp")
            tmp_path.write_text(
                json.dumps(self._chain_head_dict(), sort_keys=True),
                encoding="utf-8",
            )
            os.replace(tmp_path, self._chain_head_path)
        except OSError:
            # 链头是加速结构，写失败（如权限/盘满）不影响事件流正确性。
            pass

    def read_chain_head(self) -> Optional[Dict[str, Any]]:
        """读取链头缓存。损坏或不存在返回 None（调用方不得依赖它验链）。"""
        if self._chain_head_path is None:
            return None
        try:
            raw = self._chain_head_path.read_text(encoding="utf-8")
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            # 链头损坏是可接受的——它是可丢弃加速结构，返回 None 即可。
            return None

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


# v2 §7 第 3b 步：GLOBAL_EVENT_LOG 从自研 JSONL 单文件后端，替换为惰性
# SQLite 事实源后端（events.db）。惰性避免「import 即建库」的副作用。
# 对外接口（append/query/size/verify_chain/get_last_hash/检查点等）与 EventLog
# 逐条等价（见 test_sqlite_event_log_parity.py），90+ 调用方无需改动。
# 历史 events.jsonl 数据不自动迁移（留在原地，可后续单独补迁移脚本）。
from quant_swarm.core.event_log.sqlite_event_log import LazySqliteEventLog

GLOBAL_EVENT_LOG = LazySqliteEventLog("events.db")
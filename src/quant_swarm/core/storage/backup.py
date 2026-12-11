"""
备份与恢复（v4.0）。

关键设计：
1. 段文件提交即触发增量备份。
2. 链头单独备份。
3. 定义 RPO（最多丢多少事件）与 RTO（多久恢复）。
4. 定期恢复演练：从备份拉回 → verify_chain → 重建投影 → 比对关键指标。
5. 演练覆盖"备份本身损坏"和"链头丢失"两种情况。
"""
import hashlib
import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Dict, Any

from quant_swarm.core.storage.segment_log import ChainHead


def _detect_format(source_dir: Path) -> str:
    """检测事件流源格式。

    返回 "segment"（分段格式：segment_*.jsonl）或 "single"（单文件格式：
    events.jsonl，主链路 EventLog 使用）。

    v6.24 修复：旧实现只认 segment_*.jsonl，主链路 EventLog 是单文件
    events.jsonl，导致备份器面对空目录、静默备份不到任何事件。现按
    源目录实际内容自动识别。

    v6.26 修正：链头 `_chain_head.json` 不再作为分段判据——收敛后 EventLog
    （单文件）也写链头缓存，两种格式都可能有 `_chain_head.json`。判据改为：
    有 segment_*.jsonl → 分段；否则有 events.jsonl → 单文件。
    """
    # v6.28：SQLite 事实源（.db）优先识别——白纸重构后主链路事实源是
    # events.db，这是生产主路径；segment/single 是历史 JSONL 骨架（只读兼容）。
    if list(source_dir.glob("*.db")):
        return "sqlite"
    if list(source_dir.glob("segment_*.jsonl")):
        return "segment"
    if (source_dir / "events.jsonl").exists():
        return "single"
    # 都不存在：默认按分段处理（保持历史行为），backup 会得到空结果但不报错
    return "segment"


@dataclass
class BackupConfig:
    """备份配置。"""
    rpo_seconds: int = 300       # 最多丢 5 分钟的事件
    rto_seconds: int = 1800      # 30 分钟内恢复
    retention_days: int = 30     # 备份保留 30 天


@dataclass
class BackupRecord:
    """备份记录。"""
    backup_id: str
    source_dir: str
    backup_dir: str
    n_segments: int
    max_committed_seq: int
    latest_event_hash: str
    created_at: float


class BackupManager:
    """
    备份管理器。

    用法：
        manager = BackupManager(config=BackupConfig())
        record = manager.backup("/events_dir/", "/backup/events/")
    """

    def __init__(self, config: Optional[BackupConfig] = None):
        self.config = config or BackupConfig()

    def backup(self, source_dir: str, backup_dir: str) -> BackupRecord:
        """备份事件流（自动识别单文件/分段两种格式）。"""
        source = Path(source_dir)
        backup = Path(backup_dir)
        backup.mkdir(parents=True, exist_ok=True)
        fmt = _detect_format(source)

        n_segments = 0
        max_seq = 0
        latest_hash = "GENESIS"

        if fmt == "sqlite":
            # SQLite 事实源：复制整个 .db 文件（WAL 下需先 checkpoint 保证
            # 一致性快照），位点用 SqliteEventLog.get_last_hash + size 取。
            db_files = sorted(source.glob("*.db"))
            from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog
            for db in db_files:
                # 先 checkpoint 把 WAL 合入主库，再复制出一致性快照。
                _checkpoint_db(db)
                shutil.copy2(db, backup / db.name)
            if db_files:
                log = SqliteEventLog(str(db_files[-1]))
                n_segments = len(db_files)
                max_seq = log.size()
                latest_hash = log.get_last_hash()
        elif fmt == "segment":
            # 1) 复制段文件
            segments = sorted(source.glob("segment_*.jsonl"))
            for seg in segments:
                dst = backup / seg.name
                if not dst.exists():
                    shutil.copy2(seg, dst)
            # 2) 复制链头
            head_src = source / "_chain_head.json"
            if head_src.exists():
                shutil.copy2(head_src, backup / "_chain_head.json")
            # 3) 从链头取位点
            head = self._load_head(source)
            n_segments = len(segments)
            max_seq = head.max_committed_seq if head else 0
            latest_hash = head.latest_event_hash if head else "GENESIS"
        else:
            # 单文件格式：复制 events.jsonl，位点从文件尾部回读
            single = source / "events.jsonl"
            if single.exists():
                shutil.copy2(single, backup / "events.jsonl")
            n_segments = 1 if single.exists() else 0
            tail = _read_single_tail(single)
            max_seq = tail[0]
            latest_hash = tail[1]

        # 4) 记录备份
        record = BackupRecord(
            backup_id=f"backup_{int(time.time())}",
            source_dir=str(source),
            backup_dir=str(backup),
            n_segments=n_segments,
            max_committed_seq=max_seq,
            latest_event_hash=latest_hash,
            created_at=time.time(),
        )

        # 5) 写备份记录
        record_path = backup / "_backup_record.json"
        record_path.write_text(
            json.dumps({
                "backup_id": record.backup_id,
                "source_dir": record.source_dir,
                "backup_dir": record.backup_dir,
                "n_segments": record.n_segments,
                "max_committed_seq": record.max_committed_seq,
                "latest_event_hash": record.latest_event_hash,
                "created_at": record.created_at,
                "format": fmt,
            }, indent=2),
            encoding="utf-8",
        )

        return record

    def restore(self, backup_dir: str, restore_dir: str) -> Dict[str, Any]:
        """
        恢复事件流。

        返回：恢复结果（含 verify_chain 结果）。
        """
        backup = Path(backup_dir)
        restore = Path(restore_dir)
        restore.mkdir(parents=True, exist_ok=True)
        fmt = _detect_format(backup)

        if fmt == "sqlite":
            # SQLite 事实源：复制 .db 文件，用 SqliteEventLog 验链。
            db_files = sorted(backup.glob("*.db"))
            for db in db_files:
                shutil.copy2(db, restore / db.name)
            from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog
            n_segments = len(db_files)
            errors = []
            for db in db_files:
                log = SqliteEventLog(str(restore / db.name))
                errors.extend(log.verify_chain())
        elif fmt == "segment":
            # 1) 复制段文件
            segments = sorted(backup.glob("segment_*.jsonl"))
            for seg in segments:
                shutil.copy2(seg, restore / seg.name)
            # 2) 复制链头
            head_src = backup / "_chain_head.json"
            if head_src.exists():
                shutil.copy2(head_src, restore / "_chain_head.json")
            # 3) 验证链（阶段 3：统一走 EventLog 读路径）
            #    v6.27 修复：EventLog 分段模式不落盘 seq（seq 是派生量），
            #    而 SegmentLog._verify_deep 依赖落盘 seq 排序，会 KeyError。
            #    改接 EventLog（按段文件名+行序读，不依赖 seq）。
            from quant_swarm.core.event_log import EventLog
            log = EventLog(str(restore / "events.jsonl"), segment_size=1)
            errors = log.verify_chain()
            n_segments = len(segments)
        else:
            # 单文件格式
            single = backup / "events.jsonl"
            n_segments = 0
            if single.exists():
                shutil.copy2(single, restore / "events.jsonl")
                n_segments = 1
            from quant_swarm.core.event_log.chain_verifier import ChainVerifier
            errors = ChainVerifier.verify_from_file(str(restore / "events.jsonl"))

        return {
            "restored_dir": str(restore),
            "n_segments": n_segments,
            "verify_errors": errors,
            "ok": len(errors) == 0,
        }

    def drill_restore(self, backup_dir: str, restore_dir: str) -> Dict[str, Any]:
        """
        恢复演练。

        模拟"备份本身损坏"和"链头丢失"两种情况。
        """
        result = self.restore(backup_dir, restore_dir)

        from quant_swarm.core.event_log import EventLog

        # 场景 0：SQLite 事实源（.db）的故障注入——篡改中间事件内容，验链检出。
        # 这是「段截断/篡改检测」在 SQLite 下的等价物（负向对照）：篡改任意
        # 一条的 content_hash，会使其后继事件的 prev_hash 不匹配，验链必检出。
        db_files = sorted(Path(restore_dir).glob("*.db"))
        if db_files:
            import sqlite3
            from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog
            db = db_files[-1]
            conn = sqlite3.connect(str(db))
            conn.execute("DROP TRIGGER IF EXISTS events_no_update")
            # 篡改中间一条（id=2 若存在）的 content_hash
            conn.execute(
                "UPDATE events SET content_hash='deadbeef' WHERE id=2")
            conn.commit()
            conn.close()
            log = SqliteEventLog(str(db))
            errors = log.verify_chain()
            result["tamper_test"] = {
                "errors_detected": len(errors) > 0,
                "n_errors": len(errors),
            }

        # 场景 1：链头丢失
        head_path = Path(restore_dir) / "_chain_head.json"
        head_existed = head_path.exists()
        if head_existed:
            head_path.unlink()
            # 阶段 3：链头丢失后仍可读（链头是可丢弃加速结构）。
            log = EventLog(str(Path(restore_dir) / "events.jsonl"),
                           segment_size=1)
            result["head_lost_test"] = {
                "head_existed": True,
                "recovered_n_events": log.size(),
            }

        # 场景 2：段文件被截断
        segments = sorted(Path(restore_dir).glob("segment_*.jsonl"))
        if segments:
            last_seg = segments[-1]
            original_size = last_seg.stat().st_size
            with open(last_seg, "r+b") as f:
                f.truncate(original_size // 2)
            log = EventLog(str(Path(restore_dir) / "events.jsonl"),
                           segment_size=1)
            errors = log.verify_chain()
            result["truncation_test"] = {
                "errors_detected": len(errors) > 0,
                "n_errors": len(errors),
            }

        return result

    @staticmethod
    def _load_head(source: Path) -> Optional[ChainHead]:
        """加载链头。"""
        head_path = source / "_chain_head.json"
        if not head_path.exists():
            return None
        with open(head_path, "r", encoding="utf-8") as f:
            return ChainHead.from_dict(json.load(f))


def _read_single_tail(events_file: Path) -> tuple:
    """从单文件 events.jsonl 回读 (max_seq, latest_hash)。

    位点以文件行数为 seq（EventLog 的 seq 即 append 顺序计数，从 1 起）。
    若文件不存在或为空，返回 (0, "GENESIS")。
    """
    if not events_file.exists():
        return (0, "GENESIS")
    n_lines = 0
    last_hash = "GENESIS"
    with open(events_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            n_lines += 1
            try:
                obj = json.loads(line)
            except (ValueError, TypeError):
                continue
            if isinstance(obj, dict) and obj.get("content_hash"):
                last_hash = obj["content_hash"]
    return (n_lines, last_hash)


def _checkpoint_db(db_path: Path) -> None:
    """把 SQLite 的 WAL 合入主库，产出可安全复制的、自洽的一致性快照。

    备份 .db 前必须做这一步：否则直接 copy 主库文件会漏掉 WAL 里尚未
    checkpoint 的已提交事务，导致复制出的快照丢事件。
    """
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
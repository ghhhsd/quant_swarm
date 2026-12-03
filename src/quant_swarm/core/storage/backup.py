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

from quant_swarm.core.storage.segment_log import SegmentLog, ChainHead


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
        """备份事件流。"""
        source = Path(source_dir)
        backup = Path(backup_dir)
        backup.mkdir(parents=True, exist_ok=True)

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

        # 3) 记录备份
        head = self._load_head(source)
        record = BackupRecord(
            backup_id=f"backup_{int(time.time())}",
            source_dir=str(source),
            backup_dir=str(backup),
            n_segments=len(segments),
            max_committed_seq=head.max_committed_seq if head else 0,
            latest_event_hash=head.latest_event_hash if head else "GENESIS",
            created_at=time.time(),
        )

        # 4) 写备份记录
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

        # 1) 复制段文件
        segments = sorted(backup.glob("segment_*.jsonl"))
        for seg in segments:
            shutil.copy2(seg, restore / seg.name)

        # 2) 复制链头
        head_src = backup / "_chain_head.json"
        if head_src.exists():
            shutil.copy2(head_src, restore / "_chain_head.json")

        # 3) 验证链
        log = SegmentLog(str(restore))
        errors = log.verify_chain(deep=True)

        return {
            "restored_dir": str(restore),
            "n_segments": len(segments),
            "verify_errors": errors,
            "ok": len(errors) == 0,
        }

    def drill_restore(self, backup_dir: str, restore_dir: str) -> Dict[str, Any]:
        """
        恢复演练。

        模拟"备份本身损坏"和"链头丢失"两种情况。
        """
        result = self.restore(backup_dir, restore_dir)

        # 场景 1：链头丢失
        head_path = Path(restore_dir) / "_chain_head.json"
        head_existed = head_path.exists()
        if head_existed:
            head_path.unlink()
            log = SegmentLog(str(restore_dir))
            head_recovery = log.get_chain_head()
            result["head_lost_test"] = {
                "head_existed": True,
                "recovered_max_seq": head_recovery.max_committed_seq,
            }

        # 场景 2：段文件被截断
        segments = sorted(Path(restore_dir).glob("segment_*.jsonl"))
        if segments:
            last_seg = segments[-1]
            original_size = last_seg.stat().st_size
            with open(last_seg, "r+b") as f:
                f.truncate(original_size // 2)
            log = SegmentLog(str(restore_dir))
            errors = log.verify_chain(deep=True)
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
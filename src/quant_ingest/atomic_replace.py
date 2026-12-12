"""
本机制是 POSIX rename(2)的原子文件替换

关键设计：
1. 写 staging/<run_id>/<partition>.parquet（未提交，读路径忽略 staging）
2. 全部写完并回读校验（行数、schema、校验和）
3. 写 _SUCCESS 提交标记（含文件清单 + 校验和 + 时间 + 触发事件 id）
4. 原子 rename/move 到正式分区目录

判定"某日期分区存在"的唯一标准是提交标记，不是文件存在。
崩溃后重启只需清 staging，不动已提交数据。
"""
import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Dict, Any, Iterator

import polars as pl

from quant_ingest.event_sink import EventSink
from quant_ingest.file_lock import dir_lock

from quant_ingest.events import TWO_PHASE_COMMIT_COMPLETED, TWO_PHASE_COMMIT_FAILED


@contextmanager
def _null_lock() -> Iterator[None]:
    """无锁直通（仅测试夹具/独立构造 StagingContext 时用）。"""
    yield

@dataclass
class FileManifest:
    """单文件清单。"""
    partition: str              # 分区名（如 "date=2018-01-01"）
    relative_path: str          # 相对路径
    row_count: int
    checksum: str               # sha256


@dataclass
class CommitMarker:
    """
    提交标记（_SUCCESS）。

    - manifest_hash：manifest 的内容哈希
    - files：文件清单
    - timestamp：提交时间
    - event_id：触发提交的事件 id（可选）
    """
    manifest_hash: str
    files: List[FileManifest]
    timestamp: float
    batch_id: str
    event_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "manifest_hash": self.manifest_hash,
            "files": [
                {
                    "partition": f.partition,
                    "relative_path": f.relative_path,
                    "row_count": f.row_count,
                    "checksum": f.checksum,
                }
                for f in self.files
            ],
            "timestamp": self.timestamp,
            "batch_id": self.batch_id,
            "event_id": self.event_id,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=False)


class AtomicFileCommitterBase:
    """
    原子文件提交器（内部实现基类）。

    用法：
        committer = AtomicFileCommitter(target_dir="data/")
        with committer.stage("batch_001") as staging:
            staging.write_partition("date=2018-01-01", df1)
            staging.write_partition("date=2018-01-02", df2)
        # 退出 with 时自动提交（或异常时自动清理）
    """

    def __init__(self, target_dir: str,
                 staging_dir: Optional[str] = None,
                 *, event_log: EventSink):
        self.target_dir = Path(target_dir)
        self.target_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir = Path(staging_dir or (self.target_dir / ".staging"))
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.event_log = event_log
        # 进程内可重入锁：append_partitioned 在外层持锁（判断+写入+提交），
        # _commit 又在锁内复用同一把锁。若每次进入都重新 open 锁文件并 flock，
        # 会因「同进程新 fd 请求 LOCK_EX」而自锁死。用重入计数：只有外层首次
        # 进入才真正取文件锁，嵌套进入只计数不加锁，最外层退出才释放。
        self._reentrant = threading.RLock()
        self._lock_depth = 0

    @contextmanager
    def lock(self) -> Iterator[None]:
        """对 target_dir 取可重入文件锁（跨进程互斥 + 进程内可重入）。

        供 append_partitioned 等「判断 + 写入 + 提交」需整体原子化的路径，
        在 stage 之前持有；_commit 内部复用同一把锁，嵌套进入不重复加锁。
        """
        with self._reentrant:
            if self._lock_depth == 0:
                self._dir_lock_cm = dir_lock(self.target_dir)
                self._dir_lock_cm.__enter__()
            self._lock_depth += 1
        try:
            yield
        finally:
            with self._reentrant:
                self._lock_depth -= 1
                if self._lock_depth == 0:
                    self._dir_lock_cm.__exit__(None, None, None)
                    self._dir_lock_cm = None

    def stage(self, batch_id: Optional[str] = None) -> "StagingContext":
        """创建 staging 上下文。"""
        run_id = batch_id or f"run_{uuid.uuid4().hex[:12]}"
        staging_path = self.staging_dir / run_id
        staging_path.mkdir(parents=True, exist_ok=True)
        return StagingContext(
            run_id=run_id,
            staging_path=staging_path,
            target_dir=self.target_dir,
            event_log=self.event_log,
            lock=self.lock,
        )

    def clean_staging(self) -> int:
        """清理残留 staging（崩溃恢复时调用）。"""
        count = 0
        if self.staging_dir.exists():
            for path in self.staging_dir.iterdir():
                if path.is_dir():
                    shutil.rmtree(path)
                    count += 1
        return count

    def is_partition_committed(self, partition: str) -> bool:
        """判定分区是否已提交（看提交标记，不看文件存在）。"""
        marker_path = self.target_dir / partition / "_SUCCESS"
        return marker_path.exists()

    def load_commit_marker(self, partition: str) -> Optional[CommitMarker]:
        """加载提交标记。"""
        marker_path = self.target_dir / partition / "_SUCCESS"
        if not marker_path.exists():
            return None
        with open(marker_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return CommitMarker(
            manifest_hash=data["manifest_hash"],
            files=[
                FileManifest(
                    partition=f["partition"],
                    relative_path=f["relative_path"],
                    row_count=f["row_count"],
                    checksum=f["checksum"],
                )
                for f in data["files"]
            ],
            timestamp=data["timestamp"],
            batch_id=data["batch_id"],
            event_id=data.get("event_id"),
        )


class AtomicFileCommitter(AtomicFileCommitterBase):
    """原子文件提交器（v5.2 对外名称）。

    README 明确「不叫 2PC」：本类语义是 POSIX rename(2) 原子替换 +
    提交标记，不是分布式两阶段提交。历史导入名以别名保留，但源码中
    不再声明 TwoPhaseCommitter 类，避免错标签回归。
    """


# 兼容历史导入；对外统一使用 AtomicFileCommitter。
TwoPhaseCommitter = AtomicFileCommitter


class StagingContext:
    """Staging 上下文（with 语句使用）。"""

    def __init__(self, run_id: str, staging_path: Path,
                 target_dir: Path, event_log: EventSink,
                 lock=None):
        self.run_id = run_id
        self.staging_path = staging_path
        self.target_dir = target_dir
        self.event_log = event_log
        # 可重入文件锁（来自所属 committer）；独立构造时退化为无锁直通，
        # 仅测试夹具可能用到，生产路径恒由 committer.stage() 注入。
        self._lock = lock if lock is not None else _null_lock
        self._files: List[FileManifest] = []
        self._manifest_hash: str = ""

    def __enter__(self) -> "StagingContext":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            # 异常：清理 staging
            self._cleanup()
            self.event_log.append(TWO_PHASE_COMMIT_FAILED, {
                "run_id": self.run_id,
                "error": str(exc_val),
            })
            return False
        # 正常：提交（_commit 内部预检失败也会抛错，需在此捕获清理，
        # 避免 staging 残留，见 v5.3 P1-1）
        try:
            self._commit()
        except Exception as e:
            self._cleanup()
            self.event_log.append(TWO_PHASE_COMMIT_FAILED, {
                "run_id": self.run_id,
                "error": str(e),
            })
            raise
        return False

    def write_partition(self, partition: str, df: pl.DataFrame) -> None:
        """写入分区到 staging。"""
        partition_dir = self.staging_path / partition
        partition_dir.mkdir(parents=True, exist_ok=True)
        file_path = partition_dir / "data.parquet"
        df.write_parquet(file_path)

        # 回读校验
        reloaded = pl.read_parquet(file_path)
        if reloaded.height != df.height:
            raise RuntimeError(
                f"回读校验失败：写入 {df.height} 行，读回 {reloaded.height} 行"
            )
        if reloaded.schema != df.schema:
            raise RuntimeError(
                f"回读校验失败：schema 不一致"
            )

        # 计算校验和
        checksum = hashlib.sha256(
            file_path.read_bytes()
        ).hexdigest()

        self._files.append(FileManifest(
            partition=partition,
            relative_path=f"{partition}/data.parquet",
            row_count=df.height,
            checksum=checksum,
        ))

    def set_manifest_hash(self, manifest_hash: str) -> None:
        """设置 manifest 哈希（由调用方构建 manifest 后传入）。"""
        self._manifest_hash = manifest_hash

    def _commit(self) -> None:
        """提交：原子 move 到正式目录 + 写提交标记。

        v6.24 修复 event_id 死字段：提交事件原先在 marker 之后才 append，
        CommitMarker.event_id 永远拿不到触发事件。现改为先 append 提交事件、
        用其 content_hash（哈希链内稳定唯一）作为 event_id 回填进 marker，
        使 L1→L0 绑定双向成立——从 parquet 分区可反查到触发提交的事件。

        多进程安全（阶段 4）：预检「目标分区不存在」与逐分区 `os.rename`
        之间是跨进程竞态——两个进程各自预检通过、各自 rename 到同一目标，
        后者静默覆盖前者、前者留下部分提交中间态。用 `dir_lock(target_dir)`
        把「预检 + move」收进同一临界区，等价 v5.9 锁内判定权威状态。
        """
        # 0) 文件锁：预检 + move 必须在锁内，否则跨进程竞态（见 docstring）。
        #    用可重入锁：append_partitioned 已在锁内时，此处只计数不加锁。
        with self._lock():
            self._commit_locked()

    def _commit_locked(self) -> None:
        """持锁状态下执行提交（预检 → 提交事件 → 写标记 → 原子 move）。"""
        # 1) 预检：一次性确认所有目标分区都不存在，再开始逐分区 move。
        #    v5.3 P1-1：原实现逐分区 `if dst.exists(): raise`，若第 N 个分区
        #    已存在，前 N-1 个已被 rename 进正式目录，留下部分提交中间态且
        #    无法回滚。改为先全量预检，任何冲突都在 move 前抛出，正式目录
        #    零污染。锁内预检保证「判不存在」与「rename」之间无他进程插入。
        for f in self._files:
            dst = self.target_dir / f.partition
            if dst.exists():
                raise RuntimeError(
                    f"分区 {f.partition} 已存在，禁止覆盖（分区级不可变）"
                )

        # 2) 先记录提交事件，取其 content_hash 作 event_id（L1→L0 绑定）。
        #    放在 move 之前：若后续 move 失败，事件已存在可反查失败现场，
        #    且 __exit__ 会补写 TWO_PHASE_COMMIT_FAILED 留痕。
        ev = self.event_log.append(TWO_PHASE_COMMIT_COMPLETED, {
            "run_id": self.run_id,
            "n_files": len(self._files),
            "manifest_hash": self._manifest_hash,
            "partitions": [f.partition for f in self._files],
        })
        event_id = ev.content_hash

        # 3) 写 _SUCCESS 到 staging（携带 event_id）
        marker = CommitMarker(
            manifest_hash=self._manifest_hash,
            files=self._files,
            timestamp=time.time(),
            batch_id=self.run_id,
            event_id=event_id,
        )
        marker_path = self.staging_path / "_SUCCESS"
        marker_path.write_text(marker.to_json(), encoding="utf-8")
        # 分区级提交标记必须与分区一起原子移动；否则正式目录里只有数据，
        # is_partition_committed 永远返回 False。
        for f in self._files:
            partition_marker = self.staging_path / f.partition / "_SUCCESS"
            partition_marker.write_text(marker.to_json(), encoding="utf-8")

        # 4) 逐分区原子 move（同文件系统）
        for f in self._files:
            src = self.staging_path / f.partition
            dst = self.target_dir / f.partition
            os.rename(src, dst)

        # 5) 清理 staging
        self._cleanup()

    def _cleanup(self) -> None:
        """清理 staging。"""
        if self.staging_path.exists():
            shutil.rmtree(self.staging_path)
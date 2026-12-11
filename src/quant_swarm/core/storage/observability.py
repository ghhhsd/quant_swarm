"""
存储层可观测性（v4.0）。

关键设计：
1. 采集存储层 SLO：提交延迟、staging 残留数、段大小、验链耗时、
   投影滞后、孤儿文件数、schema 漂移告警、每因子存储与 IO 成本。
2. 配套故障注入测试。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from pathlib import Path
import time


@dataclass
class StorageMetrics:
    """存储层指标。"""
    commit_latency_ms: float = 0.0
    staging_residual_count: int = 0
    n_segments: int = 0
    avg_segment_size_bytes: float = 0.0
    verify_chain_latency_ms: float = 0.0
    projection_lag: int = 0
    orphan_file_count: int = 0
    schema_drift_alerts: int = 0
    storage_per_factor_bytes: float = 0.0
    io_per_factor: float = 0.0


class StorageObserver:
    """
    存储层观测器。

    用法：
        observer = StorageObserver()
        metrics = observer.collect(event_dir="events_dir/")
    """

    def __init__(self):
        self._commit_start: Optional[float] = None
        self._commit_latencies: List[float] = []

    def start_commit(self) -> None:
        """开始提交计时。"""
        self._commit_start = time.time()

    def end_commit(self) -> None:
        """结束提交计时。"""
        if self._commit_start is not None:
            latency_ms = (time.time() - self._commit_start) * 1000
            self._commit_latencies.append(latency_ms)
            self._commit_start = None

    def collect(self, event_dir: str,
                staging_dir: Optional[str] = None) -> StorageMetrics:
        """采集指标。"""
        event_path = Path(event_dir)
        metrics = StorageMetrics()

        # 1) 提交延迟
        if self._commit_latencies:
            metrics.commit_latency_ms = sum(self._commit_latencies) / len(
                self._commit_latencies)

        # 2) staging 残留
        if staging_dir:
            staging_path = Path(staging_dir)
            if staging_path.exists():
                metrics.staging_residual_count = sum(
                    1 for _ in staging_path.iterdir() if _.is_dir()
                )

        # 3) 段大小 / SQLite 页数（v6.28：SQLite 事实源下「段数」映射为
        #    「数据库文件数」，「平均段大小」映射为「文件大小」；segment_*.jsonl
        #    历史骨架仍按段文件统计）
        segments = sorted(event_path.glob("segment_*.jsonl"))
        db_files = sorted(event_path.glob("*.db"))
        if db_files:
            metrics.n_segments = len(db_files)
            total_size = sum(s.stat().st_size for s in db_files)
            metrics.avg_segment_size_bytes = (
                total_size / len(db_files) if db_files else 0.0)
            # 验链（SQLite 事实源）
            from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog
            start = time.time()
            for db in db_files:
                SqliteEventLog(str(db)).verify_chain()
            metrics.verify_chain_latency_ms = (time.time() - start) * 1000
            return metrics
        metrics.n_segments = len(segments)
        if segments:
            total_size = sum(s.stat().st_size for s in segments)
            metrics.avg_segment_size_bytes = total_size / len(segments)

        # 4) 验链耗时（阶段 3：统一走 EventLog 读路径，不依赖落盘 seq）
        from quant_swarm.core.event_log import EventLog
        start = time.time()
        log = EventLog(str(event_path / "events.jsonl"), segment_size=1)
        log.verify_chain()
        metrics.verify_chain_latency_ms = (time.time() - start) * 1000

        return metrics

    def reset(self) -> None:
        """重置指标。"""
        self._commit_latencies.clear()
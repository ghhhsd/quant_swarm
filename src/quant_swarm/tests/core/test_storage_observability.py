"""存储层可观测性测试。"""
import pytest
from quant_swarm.core.storage import StorageObserver, StorageMetrics
from quant_swarm.core.storage import SegmentLog


def test_commit_latency(tmp_path):
    """提交延迟。"""
    observer = StorageObserver()
    observer.start_commit()
    observer.end_commit()
    metrics = observer.collect(str(tmp_path))
    assert metrics.commit_latency_ms >= 0


def test_collect_metrics(tmp_path):
    """采集指标。"""
    log = SegmentLog(str(tmp_path), segment_size=5)
    for i in range(10):
        log.append("test", {"i": i})

    observer = StorageObserver()
    metrics = observer.collect(str(tmp_path))
    assert metrics.n_segments >= 2
    assert metrics.avg_segment_size_bytes > 0
    assert metrics.verify_chain_latency_ms >= 0
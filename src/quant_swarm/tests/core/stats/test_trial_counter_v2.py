"""N 口径测试（v5.1：被统计结果筛过即计数）。

覆盖：
1. PROPOSED 不计入 N
2. PROXY_SCREENED 计入 N
3. L2_ENCODED 计入 N
4. 同一 hid 多个层级只计一次
5. 按层级统计
6. 代理打分拒绝也计入 N
7. summary 结构完整
"""
import pytest

from quant_swarm.core.stats import SearchBatchCounter, ScreeningLevel
from quant_swarm.core.event_log import SqliteEventLog


def _make_counter(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    return SearchBatchCounter(log), log


def test_proposed_not_counted(tmp_path):
    """PROPOSED 不计入 N。"""
    counter, _ = _make_counter(tmp_path)
    counter.record("batch_001", "h_001", ScreeningLevel.PROPOSED)
    assert counter.get_n("batch_001") == 0


def test_proxy_screened_counted(tmp_path):
    """PROXY_SCREENED 计入 N。"""
    counter, _ = _make_counter(tmp_path)
    counter.record("batch_001", "h_001", ScreeningLevel.PROXY_SCREENED,
                   proxy_score=0.8)
    assert counter.get_n("batch_001") == 1


def test_l2_encoded_counted(tmp_path):
    """L2_ENCODED 计入 N。"""
    counter, _ = _make_counter(tmp_path)
    counter.record("batch_001", "h_001", ScreeningLevel.L2_ENCODED)
    assert counter.get_n("batch_001") == 1


def test_dedup_counted_once(tmp_path):
    """同一 hid 多个层级只计一次。"""
    counter, _ = _make_counter(tmp_path)
    counter.record("batch_001", "h_001", ScreeningLevel.PROXY_SCREENED)
    counter.record("batch_001", "h_001", ScreeningLevel.L2_ENCODED)
    counter.record("batch_001", "h_001", ScreeningLevel.BACKTESTED)
    assert counter.get_n("batch_001") == 1


def test_n_by_level(tmp_path):
    """按层级统计。"""
    counter, _ = _make_counter(tmp_path)
    counter.record("batch_001", "h_001", ScreeningLevel.PROPOSED)
    counter.record("batch_001", "h_002", ScreeningLevel.PROXY_SCREENED)
    counter.record("batch_001", "h_003", ScreeningLevel.L2_ENCODED)
    n_by_level = counter.get_n_by_level("batch_001")
    assert n_by_level[ScreeningLevel.PROPOSED.value] == 1
    assert n_by_level[ScreeningLevel.PROXY_SCREENED.value] == 1
    assert n_by_level[ScreeningLevel.L2_ENCODED.value] == 1
    # N 只数 proxy + l2
    assert counter.get_n("batch_001") == 2


def test_proxy_rejected_still_counted(tmp_path):
    """代理打分拒绝也计入 N（因为看了统计结果）。"""
    counter, _ = _make_counter(tmp_path)
    counter.record("batch_001", "h_001", ScreeningLevel.PROXY_SCREENED,
                   proxy_score=0.01)
    assert counter.get_n("batch_001") == 1


def test_multi_batch_independent(tmp_path):
    """多批次独立计数。"""
    counter, _ = _make_counter(tmp_path)
    counter.record("batch_a", "h_001", ScreeningLevel.PROXY_SCREENED)
    counter.record("batch_a", "h_002", ScreeningLevel.L2_ENCODED)
    counter.record("batch_b", "h_003", ScreeningLevel.PROXY_SCREENED)
    assert counter.get_n("batch_a") == 2
    assert counter.get_n("batch_b") == 1


def test_summary_structure(tmp_path):
    """summary 结构完整。"""
    counter, _ = _make_counter(tmp_path)
    counter.record("batch_a", "h_001", ScreeningLevel.L2_ENCODED)
    summary = counter.summary()
    assert "n_batches" in summary
    assert "by_batch" in summary
    assert summary["n_batches"] == 1
    assert "n_counted" in summary["by_batch"]["batch_a"]
    assert "n_by_level" in summary["by_batch"]["batch_a"]


def test_get_records_by_level(tmp_path):
    """按层级筛选记录。"""
    counter, _ = _make_counter(tmp_path)
    counter.record("batch_001", "h_001", ScreeningLevel.PROPOSED)
    counter.record("batch_001", "h_002", ScreeningLevel.PROXY_SCREENED)
    records = counter.get_records("batch_001", ScreeningLevel.PROPOSED)
    assert len(records) == 1
    assert records[0].hid == "h_001"
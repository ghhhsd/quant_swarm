"""N 口径测试。"""
import pytest
from quant_swarm.core.stats.trial_counter import (
    SearchBatchCounter, ScreeningLevel, TrialRecord,
)
from quant_swarm.core.event_log import SqliteEventLog


def test_proposed_not_counted(tmp_path):
    """PROPOSED 不计入 N。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.PROPOSED)
    assert counter.get_n("batch_001") == 0


def test_proxy_screened_counted(tmp_path):
    """PROXY_SCREENED 计入 N。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.PROXY_SCREENED,
                   proxy_score=0.8)
    assert counter.get_n("batch_001") == 1


def test_l2_encoded_counted(tmp_path):
    """L2_ENCODED 计入 N。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.L2_ENCODED)
    assert counter.get_n("batch_001") == 1


def test_dedup_counted_once(tmp_path):
    """同一 hid 多个层级只计一次。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.PROXY_SCREENED)
    counter.record("batch_001", "h_001", ScreeningLevel.L2_ENCODED)
    counter.record("batch_001", "h_001", ScreeningLevel.BACKTESTED)
    assert counter.get_n("batch_001") == 1


def test_n_by_level(tmp_path):
    """按层级统计。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.PROPOSED)
    counter.record("batch_001", "h_002", ScreeningLevel.PROXY_SCREENED)
    counter.record("batch_001", "h_003", ScreeningLevel.L2_ENCODED)
    n_by_level = counter.get_n_by_level("batch_001")
    assert n_by_level[ScreeningLevel.PROPOSED.value] == 1
    assert n_by_level[ScreeningLevel.PROXY_SCREENED.value] == 1
    assert n_by_level[ScreeningLevel.L2_ENCODED.value] == 1
    assert counter.get_n("batch_001") == 2  # 只有 proxy + l2 计入


def test_proxy_rejected_counted(tmp_path):
    """代理打分拒绝也计入 N（因为看了统计结果）。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.PROXY_SCREENED,
                   proxy_score=0.01)  # 被拒
    assert counter.get_n("batch_001") == 1
    """N 口径测试。"""


def test_proposed_not_counted(tmp_path):
    """PROPOSED 不计入 N。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.PROPOSED)
    assert counter.get_n("batch_001") == 0


def test_proxy_screened_counted(tmp_path):
    """PROXY_SCREENED 计入 N。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.PROXY_SCREENED,
                   proxy_score=0.8)
    assert counter.get_n("batch_001") == 1


def test_l2_encoded_counted(tmp_path):
    """L2_ENCODED 计入 N。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.L2_ENCODED)
    assert counter.get_n("batch_001") == 1


def test_dedup_counted_once(tmp_path):
    """同一 hid 多个层级只计一次。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.PROXY_SCREENED)
    counter.record("batch_001", "h_001", ScreeningLevel.L2_ENCODED)
    counter.record("batch_001", "h_001", ScreeningLevel.BACKTESTED)
    assert counter.get_n("batch_001") == 1


def test_n_by_level(tmp_path):
    """按层级统计。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.PROPOSED)
    counter.record("batch_001", "h_002", ScreeningLevel.PROXY_SCREENED)
    counter.record("batch_001", "h_003", ScreeningLevel.L2_ENCODED)
    n_by_level = counter.get_n_by_level("batch_001")
    assert n_by_level[ScreeningLevel.PROPOSED.value] == 1
    assert n_by_level[ScreeningLevel.PROXY_SCREENED.value] == 1
    assert n_by_level[ScreeningLevel.L2_ENCODED.value] == 1
    assert counter.get_n("batch_001") == 2  # 只有 proxy + l2 计入


def test_proxy_rejected_counted(tmp_path):
    """代理打分拒绝也计入 N（因为看了统计结果）。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    counter = SearchBatchCounter(log)
    counter.record("batch_001", "h_001", ScreeningLevel.PROXY_SCREENED,
                   proxy_score=0.01)  # 被拒
    assert counter.get_n("batch_001") == 1

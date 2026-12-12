"""假设池测试。"""
import pytest
from quant_swarm.main_tier.l6_skillstore import HypothesisPool
from quant_swarm.main_tier.l1_favor import (
    NarrativeGate, Narrative, Direction, DecayPattern,
)
from quant_swarm.core.event_log import SqliteEventLog


def _make_narrative(hid="h_001"):
    return Narrative(
        hid=hid, mechanism_family="momentum",
        direction=Direction.LONG,
        conditions=["正常市场"],
        decay=DecayPattern.PERSISTENT,
        economic_logic="动量延续",
        falsifiable_statement="若 IC 不显著则证伪",
    )


def test_add_and_take(tmp_path):
    """添加和取用。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    pool = HypothesisPool(event_log=log)
    ng = NarrativeGate(log)
    n = _make_narrative()
    ng_result = ng.commit(n)

    entry = pool.add(n, ng_result.commitment, source_fid="f_001",
                     failure_reason="SYNTAX")
    assert entry is not None
    assert pool.size() == 1

    best = pool.take_best()
    assert best is not None
    assert best.reuse_count == 1


def test_dedup(tmp_path):
    """同 narrative_hash 不重复添加。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    pool = HypothesisPool(event_log=log)
    ng = NarrativeGate(log)
    n = _make_narrative()
    ng_result = ng.commit(n)

    entry1 = pool.add(n, ng_result.commitment, "f_001", "SYNTAX")
    entry2 = pool.add(n, ng_result.commitment, "f_002", "LOGIC")
    assert entry1 is not None
    assert entry2 is None  # 去重
    assert pool.size() == 1


def test_eviction(tmp_path):
    """容量超限时淘汰。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    pool = HypothesisPool(max_size=2, event_log=log)
    ng = NarrativeGate(log)

    for i in range(3):
        n = _make_narrative(hid=f"h_{i:03d}")
        ng_result = ng.commit(n)
        pool.add(n, ng_result.commitment, f"f_{i}", "SYNTAX")

    assert pool.size() == 2


def test_rebuild_from_event_log(tmp_path):
    """从事件流重建。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    pool1 = HypothesisPool(event_log=log)
    ng = NarrativeGate(log)
    n = _make_narrative()
    ng_result = ng.commit(n)
    pool1.add(n, ng_result.commitment, "f_001", "SYNTAX")

    # 重新创建池（从事件流重建）
    pool2 = HypothesisPool(event_log=log)
    assert pool2.size() == 1
    assert pool2.get("h_001") is not None


def test_stats(tmp_path):
    """统计。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    pool = HypothesisPool(event_log=log)
    ng = NarrativeGate(log)

    for i in range(3):
        n = _make_narrative(hid=f"h_{i:03d}")
        ng_result = ng.commit(n)
        pool.add(n, ng_result.commitment, f"f_{i}", "SYNTAX")

    stats = pool.stats()
    assert stats["size"] == 3
    assert "families" in stats
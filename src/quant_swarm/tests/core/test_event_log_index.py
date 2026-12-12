"""P2-1 事件索引测试（TDD）。

背景（storage_protocol.md §8.4 P2-1）：替换 EventLog.query 的全量线性扫描，
验收断言是「事件量 10 万级时按类型查询不随总量线性变慢」。

设计约束（项目纪律）：
- 索引是 L2 派生层（可丢弃加速结构），不落盘、不进 content_hash、损坏即重建；
- 索引唯一写入点是 append（与事件流同源），不得存在「索引与事实源不一致」的中间态；
- 索引命中路径不得改变查询语义——命中索引与全量扫描必须给出完全相同的结果。

测试策略：结果正确性之外，用「命中计数」探测索引确实被使用（否则退化为
线性扫描时测试仍会绿、却无法证明索引生效）。负向对照证明索引是纯加速结构：
删除/重建索引后结果与全量扫描逐条一致。
"""
import time

import pytest

from quant_swarm.core.event_log import EventLog, EventQuery, SqliteEventLog


def _append_bulk(log, n: int, types=("type_a", "type_b", "type_c")):
    """批量追加 n 条事件，类型轮转分布。"""
    for i in range(n):
        log.append(types[i % len(types)], {"i": i, "bucket": i % 5})


# ---------------------------------------------------------------------------
# 1. 正向：按类型查询命中索引，结果与全量扫描一致
# ---------------------------------------------------------------------------
def test_type_query_matches_linear_scan():
    log = SqliteEventLog(":memory:")
    _append_bulk(log, 300)

    for t in ("type_a", "type_b", "type_c", "type_missing"):
        via_index = log.query(t)
        via_scan = EventQuery.query_by_type(log.get_events(), t)
        assert via_index == via_scan, f"类型 {t} 索引结果与全量扫描不一致"


# ---------------------------------------------------------------------------
# 2. 正向：索引确实被命中（用命中计数探测，防止静默退化为线性扫描）
# ---------------------------------------------------------------------------
def test_type_query_hits_index():
    log = SqliteEventLog(":memory:")
    _append_bulk(log, 300)

    before = log.type_index_stats()["hits"]
    log.query("type_a")
    after = log.type_index_stats()["hits"]

    assert after > before, "按类型查询未命中索引（退化为线性扫描）"


# ---------------------------------------------------------------------------
# 3. 正向：组合查询（filter/scope/时间）在索引候选子集内正确过滤
# ---------------------------------------------------------------------------
def test_composite_query_on_indexed_candidates():
    log = SqliteEventLog(":memory:")
    _append_bulk(log, 300)

    # 只按类型 + filter：候选集 = type_a 全集，再按 bucket 过滤
    by_type_and_filter = log.query("type_a", filter={"bucket": 0})
    assert by_type_and_filter
    assert all(
        e.event_type == "type_a" and e.payload["bucket"] == 0
        for e in by_type_and_filter
    )
    # 与全量扫描等价
    assert by_type_and_filter == EventQuery.query(
        log.get_events(), "type_a", None, None, {"bucket": 0}, None,
    )


def test_scope_query_on_indexed_candidates():
    log = SqliteEventLog(":memory:")
    for i in range(10):
        log.append("memory_recorded", {"x": i}, scope={"session_id": f"s{i % 2}"})
    s0 = log.query("memory_recorded", scope={"session_id": "s0"})
    assert len(s0) == 5
    assert all(e.scope.get("session_id") == "s0" for e in s0)


def test_time_range_query_on_indexed_candidates():
    log = SqliteEventLog(":memory:")
    for i in range(10):
        log.append("tick", {"i": i})
        time.sleep(0.001)
    start = log.events[2].timestamp
    end = log.events[7].timestamp
    r = log.query("tick", start_time=start, end_time=end)
    assert r
    assert all(start <= e.timestamp <= end for e in r)
    assert r == EventQuery.query(
        log.get_events(), "tick", start, end, None, None,
    )


# ---------------------------------------------------------------------------
# 4. 正向：无类型参数的查询（仅时间/filter）仍正确（不走类型索引）
# ---------------------------------------------------------------------------
def test_query_without_type_still_correct():
    log = SqliteEventLog(":memory:")
    _append_bulk(log, 100)
    all_events = log.query()
    assert len(all_events) == 100
    by_filter = log.query(filter={"bucket": 1})
    assert by_filter
    assert all(e.payload["bucket"] == 1 for e in by_filter)


# ---------------------------------------------------------------------------
# 5. 正向：重载后索引重建正确（持久化 + 分段模式均覆盖）
# ---------------------------------------------------------------------------
def test_index_rebuild_on_reload(tmp_path):
    path = str(tmp_path / "idx.db")
    log1 = SqliteEventLog(path)
    _append_bulk(log1, 100)

    log2 = SqliteEventLog(path)
    assert log2.query("type_a") == log1.query("type_a")
    assert log2.query("type_b") == log1.query("type_b")


def test_index_rebuild_in_segment_mode(tmp_path):
    path = str(tmp_path / "seg")
    log1 = EventLog(path, segment_size=10)
    _append_bulk(log1, 50)  # 触发 5 个段

    log2 = EventLog(path, segment_size=10)
    assert log2.size() == 50
    assert log2.query("type_c") == log1.query("type_c")


# ---------------------------------------------------------------------------
# 6. 负向对照：索引是纯加速结构——清空/重建索引后结果仍与事实源一致
# ---------------------------------------------------------------------------
def test_index_is_droppable_acceleration_structure():
    log = SqliteEventLog(":memory:")
    _append_bulk(log, 100)

    correct = log.query("type_a")
    # 清空索引（模拟"索引损坏即重建"），查询应退化为全量扫描但结果不变
    log.drop_type_index()
    assert log.query("type_a") == correct


# ---------------------------------------------------------------------------
# 7. 负向对照：索引不进入 content_hash——篡改索引不影响事实源验链
# ---------------------------------------------------------------------------
def test_index_outside_hash_chain():
    log = SqliteEventLog(":memory:")
    _append_bulk(log, 10)

    # 篡改索引内容（不该影响事实源）
    log._type_index["type_a"] = []
    # 事实源验链仍通过（索引不是哈希覆盖字段）
    assert not log.verify_chain()
    # 事实源事件总数不变
    assert log.size() == 10


# ---------------------------------------------------------------------------
# 8. 负向对照：append 后索引立即可查（同源，不存在"索引落后于事实源"）
# ---------------------------------------------------------------------------
def test_index_tracks_append_immediately():
    log = SqliteEventLog(":memory:")
    assert log.query("fresh") == []
    log.append("fresh", {"a": 1})
    assert len(log.query("fresh")) == 1

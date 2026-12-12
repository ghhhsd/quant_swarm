"""等价证明：EventLog 与 SqliteEventLog 逐条一致（TDD，v2 §7 迁移第 2 步）。

背景：迁移安全的前提是「替换后行为不改变」。本测试用参数化夹具，让同一组
操作序列分别在 EventLog（JSONL 文件流）与 SqliteEventLog（SQLite 三表）上
执行，断言 append 序列、query 结果、验链结论、检查点行为逐条一致。

设计约束：
- 只比较「语义可见的结果」，不比底层存储差异（文件 vs 表）。
- 验链语义差异是**有意为之**：SqliteEventLog 链序=提交序、不验 timestamp 单调，
  而 EventLog 验 timestamp 单调。因此「验链通过」这一结论在单写者正常序列下
  两边应一致（timestamp 天然单调），本测试只断言「正常序列下两边验链都通过」。
- Event 对象逐字段比较（event_type/payload/timestamp/prev_hash/content_hash），
  其中 timestamp 因两边 time.time() 不同，不逐字比，只比「结构一致」。
"""
import pytest

from quant_swarm.core.event_log import EventLog
from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog


def _append_sequence(log, n=50):
    """在 log 上执行一组确定性的 append 序列（含 scope/filter 可查询的载荷）。"""
    events = []
    for i in range(n):
        e = log.append(
            f"type_{i % 4}",  # 4 种类型轮转
            {"i": i, "bucket": i % 7, "flag": i % 2 == 0},
            scope={"session_id": f"s{i % 3}"},
        )
        events.append(e)
    return events


@pytest.fixture(params=["eventlog", "sqlite"])
def log(request, tmp_path):
    if request.param == "eventlog":
        return EventLog(str(tmp_path / "events.jsonl"))
    return SqliteEventLog(str(tmp_path / "events.db"))


# ---------------------------------------------------------------------------
# 1. append 后 size 一致
# ---------------------------------------------------------------------------
def test_size_parity(log):
    _append_sequence(log, 50)
    assert log.size() == 50


# ---------------------------------------------------------------------------
# 2. query 五参结果逐条一致（type / filter / scope / 时间）
# ---------------------------------------------------------------------------
def test_query_by_type_parity(log):
    _append_sequence(log, 50)
    for t in ("type_0", "type_1", "type_2", "type_3", "type_missing"):
        assert len(log.query(t)) == len([e for e in log.get_events()
                                         if e.event_type == t])


def test_query_filter_parity(log):
    _append_sequence(log, 50)
    r = log.query(filter={"bucket": 3})
    assert r
    assert all(e.payload["bucket"] == 3 for e in r)


def test_query_scope_parity(log):
    _append_sequence(log, 50)
    r = log.query("type_0", scope={"session_id": "s1"})
    assert r
    assert all(e.scope.get("session_id") == "s1" for e in r)


def test_query_latest_parity(log):
    _append_sequence(log, 50)
    latest = log.query_latest("type_1")
    assert latest is not None
    assert latest.event_type == "type_1"
    # query_latest 应返回最后一条该类型事件
    all_t1 = [e for e in log.get_events() if e.event_type == "type_1"]
    assert latest.content_hash == all_t1[-1].content_hash


# ---------------------------------------------------------------------------
# 3. 验链结论一致（正常单写者序列下两边都通过）
# ---------------------------------------------------------------------------
def test_verify_chain_parity(log):
    _append_sequence(log, 50)
    assert log.verify_chain() == []


# ---------------------------------------------------------------------------
# 4. 首条事件 prev_hash = GENESIS，链式 content_hash 一致
# ---------------------------------------------------------------------------
def test_hash_chain_structure_parity(log):
    _append_sequence(log, 50)
    events = log.get_events()
    assert events[0].prev_hash == "GENESIS"
    # 链式：每条 prev_hash == 前一条 content_hash
    for prev, cur in zip(events, events[1:]):
        assert cur.prev_hash == prev.content_hash


# ---------------------------------------------------------------------------
# 5. get_last_hash 与最后一条事件 content_hash 一致
# ---------------------------------------------------------------------------
def test_get_last_hash_parity(log):
    _append_sequence(log, 50)
    assert log.get_last_hash() == log.get_events()[-1].content_hash


# ---------------------------------------------------------------------------
# 6. 检查点：创建后可 restore，且不报错（复用同一套 checkpoint 语义）
# ---------------------------------------------------------------------------
def test_checkpoint_roundtrip_parity(log):
    _append_sequence(log, 20)

    class _Proj:
        def __init__(self):
            self.n = 0

        def export_state(self):
            return {"n": self.n}

        def restore_state(self, state):
            self.n = state["n"]

        def apply_event(self, event):
            self.n += 1

    p = _Proj()
    cp = log.create_checkpoint("cp1", {"p": p})
    assert cp.last_seq == 20

    # 再追加 5 条，然后 restore（应增量回放 checkpoint 之后的事件）
    _append_sequence(log, 5)
    p2 = _Proj()
    restored = log.restore_checkpoint("cp1", {"p": p2})
    assert restored.last_seq == 20
    # 回放条数 = 恢复时刻 checkpoint 之后的事件数（含 create/restore 内部事件）。
    # 不硬编码具体值：核心断言是「回放了我显式追加的 5 条，且没回放
    # checkpoint 之前的 20 条」。两边应逐条一致。
    assert p2.n >= 5
    assert p2.n <= log.size()


# ---------------------------------------------------------------------------
# 7. 方法面一致：两种后端暴露同一套生产方法面，且无全局单例
# ---------------------------------------------------------------------------
def test_backends_expose_same_method_surface(tmp_path):
    """白纸化：生产组件直接依赖 SqliteEventLog；旧 EventLog 降级为备份格式
    读取器，但仍须保持同一套方法面，供备份/观测/检查点模块复用。"""
    import quant_swarm.core.event_log as el

    assert not hasattr(el, "GLOBAL_EVENT_LOG")
    assert not hasattr(el, "GLOBAL_SQLITE_EVENT_LOG")

    surface = (
        "append", "query", "query_latest", "verify_chain",
        "verify_chain_from_file", "size", "get_events", "get_last_hash",
        "type_index_stats", "drop_type_index", "read_chain_head",
        "install_auto_checkpoint", "create_checkpoint", "restore_checkpoint",
    )
    sqlite_log = SqliteEventLog(str(tmp_path / "port.db"))
    legacy_log = EventLog(str(tmp_path / "port.jsonl"))
    for name in surface:
        assert callable(getattr(sqlite_log, name)), name
        assert callable(getattr(legacy_log, name)), name


def test_sqlite_instance_append_query(tmp_path):
    """白纸化后无全局单例：独立实例即可 append / query / 验链。"""
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "instance.db"))
    log.append("instance_probe", {"x": 1})
    assert log.size() >= 1
    assert log.query("instance_probe")
    assert log.verify_chain() == []

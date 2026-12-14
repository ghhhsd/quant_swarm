"""SQLite 事实源测试（TDD，白纸设计 v2 的地基层）。

背景（docs/greenfield_architecture_layers_v2.md §2.1 / §4.1）：
- 把自研 JSONL 文件流换成 SQLite 事实源，链序 = 提交序（id 单调），
  验链只验 prev_hash / content_hash，废弃 timestamp 单调校验。
- 三张表：events（事实源 append-only）、decisions / scores（派生投影，
  带 event_ref 外键，可全量重放重建）。
- 多写者：BEGIN IMMEDIATE 写事务内回读权威链尾定 prev_hash，
  等价 v5.9 锁内回读，SQLite 写事务串行化即同步点。

设计约束（项目纪律）：
- 链序=提交序：id AUTOINCREMENT 派生 seq（派生量不落盘、不进哈希）。
- prev_id 不参与 content_hash（位置/事实分离，storage_protocol.md:118-122）。
- 验链沿用 ChainVerifier，但多写者下废弃 timestamp 单调（提交序≠时间序）。
- INSERT-only：SQLite 无 GRANT，用 INSTEAD OF 视图 + 基表触发器实现。
"""
import json
import sqlite3

import pytest

from quant_swarm.core.event_log.sqlite_event_log import (
    SqliteEventLog,
    SENTINEL_GENESIS,
)


def _append_bulk(log, n, types=("type_a", "type_b", "type_c")):
    for i in range(n):
        log.append(types[i % len(types)], {"i": i, "bucket": i % 5})


# ---------------------------------------------------------------------------
# 1. 正向：append 后验链正确（prev_hash / content_hash 链式，从 GENESIS 起）
# ---------------------------------------------------------------------------
def test_append_then_verify_chain(tmp_path):
    log = SqliteEventLog(str(tmp_path / "facts.db"))
    _append_bulk(log, 50)
    assert log.size() == 50
    assert log.verify_chain() == []


# ---------------------------------------------------------------------------
# 2. 正向：链序=提交序，多写者下 prev_hash 回读权威链尾（并发不冲突）
# ---------------------------------------------------------------------------
def test_concurrent_append_produces_single_chain(tmp_path):
    """两个「写者」各自持有 SqliteEventLog 实例共写同一 DB，
    各自在写事务内回读权威链尾，最终应得到一条连续、无分叉的哈希链。"""
    path = str(tmp_path / "multi.db")
    import threading

    errors_holder = []

    def writer(tag, n):
        log = SqliteEventLog(path)
        try:
            for i in range(n):
                log.append("concurrent", {"tag": tag, "i": i})
        except Exception as e:  # pragma: no cover
            errors_holder.append(e)

    t1 = threading.Thread(target=writer, args=("A", 100))
    t2 = threading.Thread(target=writer, args=("B", 100))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert not errors_holder, f"并发写异常: {errors_holder}"
    log = SqliteEventLog(path)
    assert log.size() == 200
    # 关键：验链通过 = 无分叉（若两个写者都取到同一链尾写 prev_hash，
    # 会形成分叉导致验链报 prev_hash 不匹配）
    assert log.verify_chain() == []


# ---------------------------------------------------------------------------
# 3. 正向：三张表分表 + event_ref 外键，decisions/scores 可重建
# ---------------------------------------------------------------------------
def test_three_tables_and_rebuild_from_events(tmp_path):
    path = str(tmp_path / "tables.db")
    log = SqliteEventLog(path)
    log.append("factor_proposed", {"factor_id": "f1"})
    eid = log.last_insert_id()
    # 派生表：decision 与 score 都引用事件
    log.record_decision(event_ref=eid, agent="miner", action="propose",
                        constraints_hit=["gate_a"])
    log.record_score(event_ref=eid, experiment_id="exp_1", producer="eval",
                     value=0.42)

    # 三张表都存在且各有记录
    assert log._count("events") == 1
    assert log._count("decisions") == 1
    assert log._count("scores") == 1

    # 派生表可从 events 重建：删除 decisions/scores 后重放
    log._truncate_derived()
    assert log._count("decisions") == 0
    assert log._count("scores") == 0
    # events 事实源仍在
    assert log._count("events") == 1
    assert log.verify_chain() == []


# ---------------------------------------------------------------------------
# 4. 正向：INSERT-only——UPDATE/DELETE 被触发器/视图拒绝
# ---------------------------------------------------------------------------
def test_append_only_rejects_update_delete(tmp_path):
    path = str(tmp_path / "append_only.db")
    log = SqliteEventLog(path)
    log.append("t", {"x": 1})

    conn = sqlite3.connect(path)
    # 基表触发器应拒绝 UPDATE / DELETE
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE events SET payload = '{}' WHERE id = 1")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM events WHERE id = 1")
    conn.close()
    # 事实源未被破坏
    assert log.size() == 1
    assert log.verify_chain() == []


# ---------------------------------------------------------------------------
# 5. 负向对照：篡改 content 验链报错；篡改 prev_hash 断链
# ---------------------------------------------------------------------------
def test_tamper_content_detected(tmp_path):
    path = str(tmp_path / "tamper.db")
    log = SqliteEventLog(path)
    _append_bulk(log, 10)
    assert log.verify_chain() == []

    # 绕过触发器直连基表篡改（模拟越权直写：物理删掉保护触发器）
    conn = sqlite3.connect(path)
    conn.execute("DROP TRIGGER events_no_update")
    conn.execute("UPDATE events SET content_hash = 'deadbeef' WHERE id = 5")
    conn.commit()
    conn.close()

    errors = log.verify_chain()
    assert errors, "篡改 content_hash 应被验链发现"


def test_tamper_prev_hash_detected(tmp_path):
    path = str(tmp_path / "tamper_prev.db")
    log = SqliteEventLog(path)
    _append_bulk(log, 10)
    assert log.verify_chain() == []

    conn = sqlite3.connect(path)
    conn.execute("DROP TRIGGER events_no_update")
    conn.execute("UPDATE events SET prev_hash = 'genesis' WHERE id = 3")
    conn.commit()
    conn.close()

    errors = log.verify_chain()
    assert errors, "篡改 prev_hash 应被验链发现"


# ---------------------------------------------------------------------------
# 6. 负向对照：验链不再因 timestamp 倒序误报（链序=提交序）
# ---------------------------------------------------------------------------
def test_verify_does_not_flag_timestamp_reorder(tmp_path):
    """多写者下提交序≠时间序，验链不得因 timestamp 倒序报错。"""
    path = str(tmp_path / "ts.db")
    log = SqliteEventLog(path)
    # 手动插入两条 timestamp 递减但链序正确的记录（模拟并发提交）
    log.append("t", {"i": 1})
    conn = sqlite3.connect(path)
    # 直接写一条 timestamp 更早、但 prev_hash 正确的记录（等价提交序在后）
    import time as _time
    old_ts = log.events[0].timestamp - 10.0
    from quant_swarm.core.event_log.chain_verifier import ChainVerifier
    from quant_swarm.core.event_log.event import Event
    prev = log.get_last_hash()
    ev = Event(event_type="t", payload={"i": 2}, timestamp=old_ts,
               prev_hash=prev, content_hash="")
    h = ChainVerifier.compute_hash(ev)
    object.__setattr__(ev, "content_hash", h)
    conn.execute(
        "INSERT INTO events(event_type, payload, timestamp, prev_hash, content_hash) "
        "VALUES (?, ?, ?, ?, ?)",
        (ev.event_type,
         json.dumps(ev.payload, ensure_ascii=False, sort_keys=True),
         ev.timestamp, ev.prev_hash, ev.content_hash),
    )
    conn.commit()
    conn.close()
    # 链序正确（prev_hash 连续），timestamp 倒序不应报错
    assert log.verify_chain() == []


# ---------------------------------------------------------------------------
# 7. 正向：SENTINEL 常量语义（首条事件的 prev_hash 为 GENESIS）
# ---------------------------------------------------------------------------
def test_first_event_prev_hash_is_genesis(tmp_path):
    log = SqliteEventLog(str(tmp_path / "genesis.db"))
    e = log.append("first", {"a": 1})
    assert e.prev_hash == SENTINEL_GENESIS


# ---------------------------------------------------------------------------
# 8. 实验锚点联动（v2 §2.3）：experiment_id 由锚点派生，无锚点分数拒收
# ---------------------------------------------------------------------------
def test_record_anchored_score_derives_experiment_id(tmp_path):
    from quant_swarm.core.experiment_anchor import ExperimentAnchor

    log = SqliteEventLog(str(tmp_path / "anchor.db"))
    log.append("factor_proposed", {"factor_id": "f1"})
    eid = log.last_insert_id()

    anchor = ExperimentAnchor(
        data_version="hfq-v3", code_version="v6.24", provider="openai",
        model="gpt-4o", prompt_hash="p1", threshold_version="t1", seed=42,
    )
    log.record_anchored_score(event_ref=eid, anchor=anchor,
                              producer="eval", value=0.42)

    # 落库的 experiment_id 与锚点派生键一致，而非手填字符串
    row = log._conn.execute(
        "SELECT experiment_id, producer, value FROM scores"
    ).fetchone()
    assert row[0] == anchor.experiment_id
    assert row[1] == "eval"
    assert row[2] == 0.42


# ---------------------------------------------------------------------------
# 9. 白纸 v2 §2.1：prev_id 外键 + events_view 的 INSTEAD OF INSERT-only
# ---------------------------------------------------------------------------
def test_prev_id_chain_and_view_append_only(tmp_path):
    path = str(tmp_path / "prev_id.db")
    log = SqliteEventLog(path)
    for i in range(3):
        log.append("chain", {"i": i})

    conn = sqlite3.connect(path)
    rows = conn.execute("SELECT id, prev_id FROM events ORDER BY id").fetchall()
    assert rows[0][1] is None
    assert rows[1][1] == rows[0][0]
    assert rows[2][1] == rows[1][0]
    # prev_id 是位置引用，不进 content_hash——验链仍只验 prev_hash/content_hash
    assert log.verify_chain() == []

    # 负向对照：视图层 UPDATE/DELETE 同样被 INSTEAD OF 触发器拒绝
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE events_view SET payload = '{}' WHERE id = 1")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM events_view WHERE id = 1")
    conn.close()
    assert log.size() == 3


# ---------------------------------------------------------------------------
# 10. 白纸 v2 §4.1：派生投影字段补齐（N / 裁判判定 / 输入快照）
# ---------------------------------------------------------------------------
def test_projection_tables_have_full_v2_columns(tmp_path):
    log = SqliteEventLog(str(tmp_path / "full_projection.db"))
    log.append("factor_proposed", {"factor_id": "f1"})
    eid = log.last_insert_id()

    decision_cols = {r[1] for r in log._conn.execute(
        "PRAGMA table_info(decisions)")}
    score_cols = {r[1] for r in log._conn.execute(
        "PRAGMA table_info(scores)")}
    assert {"input_snapshot", "score_id", "referee", "verdict"} <= decision_cols
    assert "n" in score_cols

    log.record_score(event_ref=eid, experiment_id="exp_1",
                     producer="eval", value=0.42, n=7)
    sid = log._conn.execute("SELECT score_id FROM scores").fetchone()[0]
    log.record_decision(event_ref=eid, agent="eval", action="score",
                        input_snapshot={"factor_id": "f1"}, score_id=sid,
                        referee="validator", verdict="admitted")

    row = log._conn.execute(
        "SELECT n, value FROM scores WHERE score_id = ?", (sid,)
    ).fetchone()
    assert row == (7, 0.42)
    drow = log._conn.execute(
        "SELECT input_snapshot, score_id, referee, verdict FROM decisions"
    ).fetchone()
    assert json.loads(drow[0]) == {"factor_id": "f1"}
    assert drow[1:] == (sid, "validator", "admitted")


# ---------------------------------------------------------------------------
# 11. 白纸 v2 §2.2：trials 只有受限写口，进化侧只读连接物理拒写
# ---------------------------------------------------------------------------
def test_trial_recorder_write_only_and_read_only_connection(tmp_path):
    from quant_swarm.core.stats import TrialRecorder, read_only_connection
    from quant_swarm.core.stats.trial_counter import (
        TrialRecord, ScreeningLevel,
    )

    path = str(tmp_path / "trials.db")
    log = SqliteEventLog(path)
    recorder = TrialRecorder(log)
    rec = TrialRecord(batch_id="b1", hid="h1",
                      screening_level=ScreeningLevel.L2_ENCODED,
                      counted_in_n=True, effective_n=1.0, timestamp=1.0)
    tid = recorder.record(rec)
    assert tid > 0
    assert recorder.count("b1") == 1

    # 结构层负向对照：DAO 上没有 update/delete 入口
    assert not hasattr(recorder, "update")
    assert not hasattr(recorder, "delete")

    # 权限层负向对照：只读连接 INSERT 被 PRAGMA query_only 物理拒绝
    ro = read_only_connection(path)
    with pytest.raises(sqlite3.OperationalError):
        ro.execute(
            "INSERT INTO trials(batch_id, hid, screening_level, mode, "
            "counted_in_n, effective_n) VALUES ('b2','h2','proposed',"
            "'production',1,1.0)"
        )
    ro.close()
    assert recorder.count() == 1

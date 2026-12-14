"""3b：SQLite 事实源接入备份/观测（可失败断言，TDD 红）。

验证 backup.py / observability.py 支持 .db（SQLite 事实源）：
1. _detect_format 识别 .db 为 "sqlite"
2. backup/restore 对 events.db 完整备份 + 验链恢复
3. drill_restore 对 .db 做「删尾行/篡改」故障注入，验链检出
4. observability.collect 对 events.db 采集 SLO（page_count/文件大小/验链耗时）
5. 负向对照：篡改 .db 内任意事件，verify_chain 检出
6. 白纸化：全局事件日志符号已删除，事件日志必须显式注入
"""
import json
import sqlite3
from pathlib import Path

import pytest

from quant_swarm.core.storage.backup import BackupManager, _detect_format
from quant_swarm.core.storage.observability import StorageObserver
from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog


def _make_db(tmp_path, n=5) -> str:
    """在 tmp_path 下建一个 events.db，追加 n 条事件，返回路径。"""
    db_path = str(tmp_path / "events.db")
    log = SqliteEventLog(db_path)
    for i in range(n):
        log.append(f"evt_{i}", {"i": i})
    return db_path


# ---------------------------------------------------------------------------
# 1. _detect_format 识别 .db
# ---------------------------------------------------------------------------
def test_detect_format_sqlite(tmp_path):
    (tmp_path / "events.db").write_bytes(b"")
    assert _detect_format(tmp_path) == "sqlite"


# ---------------------------------------------------------------------------
# 2. backup / restore 对 .db 完整备份 + 验链恢复
# ---------------------------------------------------------------------------
def test_backup_restore_sqlite(tmp_path):
    db_path = _make_db(tmp_path, n=5)
    src_dir = str(tmp_path)
    manager = BackupManager()

    record = manager.backup(src_dir, str(tmp_path / "backup"))
    assert record.n_segments >= 1
    assert record.max_committed_seq == 5
    assert record.latest_event_hash != "GENESIS"

    result = manager.restore(str(tmp_path / "backup"), str(tmp_path / "restore"))
    assert result["ok"] is True
    assert result["verify_errors"] == []


# ---------------------------------------------------------------------------
# 3. drill_restore 故障注入：篡改/删尾行 验链检出
# ---------------------------------------------------------------------------
def test_drill_restore_sqlite_detects_tamper(tmp_path):
    db_path = _make_db(tmp_path, n=5)
    manager = BackupManager()
    manager.backup(str(tmp_path), str(tmp_path / "backup"))

    result = manager.drill_restore(
        str(tmp_path / "backup"), str(tmp_path / "restore"))

    # 演练应返回故障注入结果：篡改被检出（负向对照）
    assert "tamper_test" in result or "truncation_test" in result
    tamper = result.get("tamper_test", result.get("truncation_test", {}))
    assert tamper.get("errors_detected") is True


# ---------------------------------------------------------------------------
# 4. observability.collect 对 .db 采集 SLO
# ---------------------------------------------------------------------------
def test_observability_collect_sqlite(tmp_path):
    _make_db(tmp_path, n=10)
    observer = StorageObserver()
    metrics = observer.collect(str(tmp_path))

    assert metrics.n_segments >= 1
    assert metrics.avg_segment_size_bytes > 0
    assert metrics.verify_chain_latency_ms >= 0


# ---------------------------------------------------------------------------
# 5. 负向对照：篡改 .db 内任意事件，verify_chain 检出
# ---------------------------------------------------------------------------
def test_sqlite_verify_detects_content_tamper(tmp_path):
    db_path = _make_db(tmp_path, n=5)

    # 模拟越权直写：DROP 触发器后篡改（触发器是 INSERT-only 的第一道防线，
    # 但可被 DROP；真正兜底是 content_hash 验链——这正是 v2「触发器挡 UPDATE、
    # 哈希链挡篡改」两层各司其职的负向对照）。
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TRIGGER events_no_update")
    conn.execute("UPDATE events SET content_hash='deadbeef' WHERE id=3")
    conn.commit()
    conn.close()

    log = SqliteEventLog(db_path)
    errors = log.verify_chain()
    assert len(errors) > 0


# ---------------------------------------------------------------------------
# 6. 白纸化：无全局事件日志，显式注入才可用
# ---------------------------------------------------------------------------
def test_global_event_log_symbols_removed():
    import quant_swarm.core.event_log as el

    assert not hasattr(el, "GLOBAL_EVENT_LOG")
    assert not hasattr(el, "GLOBAL_SQLITE_EVENT_LOG")
    assert not hasattr(el, "LazySqliteEventLog")


def test_event_log_requires_explicit_injection(tmp_path):
    import quant_swarm.core.event_log as el

    # 协议层与缺参哨兵已删除：没有可被隐式兜底的路径
    assert not hasattr(el, "EventLogLike")
    assert not hasattr(el, "REQUIRED_EVENT_LOG")
    assert not hasattr(el, "require_event_log")

    from quant_swarm.core.invariant.registry import InvariantRegistry

    with pytest.raises(TypeError):
        InvariantRegistry()

    log = SqliteEventLog(str(tmp_path / "explicit.db"))
    assert InvariantRegistry(event_log=log).event_log is log

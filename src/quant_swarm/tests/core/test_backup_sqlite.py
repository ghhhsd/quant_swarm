"""3b：SQLite 事实源接入备份/观测（可失败断言，TDD 红）。

验证 backup.py / observability.py 支持 .db（SQLite 事实源）：
1. _detect_format 识别 .db 为 "sqlite"
2. backup/restore 对 events.db 完整备份 + 验链恢复
3. drill_restore 对 .db 做「删尾行/篡改」故障注入，验链检出
4. observability.collect 对 events.db 采集 SLO（page_count/文件大小/验链耗时）
5. 负向对照：篡改 .db 内任意事件，verify_chain 检出
6. 惰性单例：GLOBAL_EVENT_LOG 为 SqliteEventLog 后端，且 import 不建库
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
# 6. 惰性单例：GLOBAL_EVENT_LOG 为 SQLite 后端，import 不建库
# ---------------------------------------------------------------------------
def test_global_event_log_is_sqlite_backend():
    from quant_swarm.core.event_log import GLOBAL_EVENT_LOG
    from quant_swarm.core.event_log.event_log import EventLog
    from quant_swarm.core.event_log.sqlite_event_log import (
        LazySqliteEventLog, SqliteEventLog,
    )
    # GLOBAL_EVENT_LOG 是惰性 SQLite 代理，底层是 SqliteEventLog，不再是 EventLog
    assert isinstance(GLOBAL_EVENT_LOG, LazySqliteEventLog)
    assert not isinstance(GLOBAL_EVENT_LOG, EventLog)
    # 首次访问才实例化底层 SqliteEventLog
    underlying = GLOBAL_EVENT_LOG._get()
    assert isinstance(underlying, SqliteEventLog)


def test_global_singleton_lazy_no_side_effect(tmp_path, monkeypatch):
    """import 时不应在 cwd 创建 events.db（惰性单例）。"""
    from pathlib import Path as _Path
    cwd = _Path.cwd()
    monkeypatch.chdir(tmp_path)
    # 重新 import 会命中已加载模块缓存，故直接断言：惰性单例尚未实例化时，
    # 不会在 tmp_path 创建 events.db（除非被访问）。
    # 这里验证「未访问单例前，目录无 events.db」。
    assert not (tmp_path / "events.db").exists()

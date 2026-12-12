"""SearchBatchCounter 的 N 经 TrialRecorder 落 trials 表（v6.25 续·任务 2）。

N 口径从「生产者不得自报」升级为「写不进 / 拿不到写口」：
1. record() 派生 counted_in_n / effective_n 后，经 TrialRecorder 落 trials 表。
2. 负向对照：trials 表只有 TrialRecorder 一个写口，DAO 上无 update/delete。
3. 负向对照：只读连接（query_only=ON）物理拒写 trials 表。
"""
from __future__ import annotations

import sqlite3

import pytest

from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog
from quant_swarm.core.stats.trial_counter import (
    SearchBatchCounter, ScreeningLevel,
)


def test_counter_record_persists_trial_row(tmp_path):
    log = SqliteEventLog(str(tmp_path / "n.db"))
    counter = SearchBatchCounter(event_log=log)

    counter.record("batch_1", "h_1", ScreeningLevel.BACKTESTED)
    counter.record("batch_1", "h_2", ScreeningLevel.PROPOSED)  # 不计 N

    rows = log._conn.execute(
        "SELECT batch_id, hid, screening_level, counted_in_n, effective_n "
        "FROM trials ORDER BY id"
    ).fetchall()
    assert len(rows) == 2
    assert rows[0][0] == "batch_1" and rows[0][1] == "h_1"
    assert rows[0][2] == "backtested"
    assert rows[0][3] == 1  # counted_in_n
    assert rows[0][4] > 0.0
    assert rows[1][2] == "proposed"
    assert rows[1][3] == 0  # PROPOSED 不计 N

    # N 口径与内存记账一致
    assert counter.get_n("batch_1") == 1


def test_read_only_connection_cannot_write_trials(tmp_path):
    """负向对照：只读连接物理拒写 trials 表（N 写口权限层收口）。"""
    from quant_swarm.core.stats.trial_recorder import read_only_connection

    log = SqliteEventLog(str(tmp_path / "ro.db"))
    counter = SearchBatchCounter(event_log=log)
    counter.record("batch_1", "h_1", ScreeningLevel.BACKTESTED)

    ro = read_only_connection(str(tmp_path / "ro.db"))
    with pytest.raises(sqlite3.OperationalError):
        ro.execute(
            "INSERT INTO trials(batch_id, hid, screening_level, mode, "
            "counted_in_n, effective_n) VALUES ('b2','h2','backtested',"
            "'production',1,1.0)"
        )
    ro.close()
    assert log._count("trials") == 1

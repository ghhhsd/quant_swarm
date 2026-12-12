"""trials 表受限写口（白纸 v2 §2.2：唯一写口落到权限层）。

`SearchBatchCounter` 负责**派生** counted_in_n / effective_n；本模块负责
**唯一写入**：应用侧只有 `TrialRecorder.record()` 一个入口，类上没有
update / delete 方法。进化侧拿到的是 `read_only_connection()` 生成的
`PRAGMA query_only = ON` 连接，物理上拿不到 INSERT 入口。

N 口径的纪律因此从「生产者不得自报」升级为「写不进 / 拿不到写口」。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Optional, Union

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.stats.trial_counter import TrialRecord


class TrialRecorder:
    """trials 表唯一写口：只暴露 record()，不提供 update/delete。"""

    def __init__(self, event_log: SqliteEventLog):
        self._event_log = event_log

    def record(self, record: TrialRecord,
               event_ref: Optional[int] = None) -> int:
        """写入一条 trial，返回 trials.id。

        `counted_in_n` 只接受调用方（系统侧 SearchBatchCounter）已派生的值；
        本 DAO 不接受来自 LLM 的裸字段——LLM 输出契约里没有 N 可填。
        """
        with self._event_log._write_lock:
            cur = self._event_log._conn.execute(
                "INSERT INTO trials(event_ref, batch_id, hid, screening_level, "
                "mode, counted_in_n, effective_n, narrative_hash, policy_hash, "
                "cluster_id, provenance, timestamp) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event_ref, record.batch_id, record.hid,
                    record.screening_level, record.mode,
                    int(bool(record.counted_in_n)), float(record.effective_n),
                    record.narrative_hash, record.policy_hash, record.cluster_id,
                    json.dumps(record.provenance or {}, ensure_ascii=False,
                               sort_keys=True),
                    float(record.timestamp),
                ),
            )
            self._event_log._conn.commit()
            return int(cur.lastrowid)

    def count(self, batch_id: Optional[str] = None) -> int:
        """只读计数，供审计/测试；不是写口。"""
        if batch_id is None:
            row = self._event_log._conn.execute(
                "SELECT COUNT(*) FROM trials").fetchone()
        else:
            row = self._event_log._conn.execute(
                "SELECT COUNT(*) FROM trials WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
        return int(row[0])


def read_only_connection(path: Union[str, Path]) -> sqlite3.Connection:
    """给进化/只读组件用的连接：query_only 物理拒绝任何写操作。"""
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA query_only = ON")
    return conn


__all__ = ["TrialRecorder", "read_only_connection"]

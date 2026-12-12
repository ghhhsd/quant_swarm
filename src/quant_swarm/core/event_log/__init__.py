"""Event Log 包入口（白纸化：SQLite 是唯一生产事实源 + 显式注入）。

- 生产事实源只有 `SqliteEventLog`，由组合根 `create_event_log()` 创建并显式传入；
- 组件直接依赖 `SqliteEventLog`，缺参即 TypeError——没有协议层、没有哨兵默认值、
  没有全局单例兜底；
- `EventLog`（JSONL）仅保留为旧备份格式读取器与兼容性测试夹具，不参与生产装配。
"""
from quant_swarm.core.event_log.event import Event
from quant_swarm.core.event_log.event_log import EventLog
from quant_swarm.core.event_log.query import EventQuery
from quant_swarm.core.event_log.chain_verifier import ChainVerifier
from quant_swarm.core.event_log.concurrency import EventLogLock, FileLock
from quant_swarm.core.event_log.checkpoint import (
    Checkpoint, CheckpointStore, CheckpointError, Projection,
    default_checkpoint_dir, verify_checkpoint, replay_from,
    AutoCheckpoint, StoredCheckpoint,
)
from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog
from quant_swarm.core.event_log.bootstrap import create_event_log

__all__ = [
    "Event", "EventLog",
    "EventQuery", "ChainVerifier", "EventLogLock", "FileLock",
    "Checkpoint", "CheckpointStore", "CheckpointError", "Projection",
    "default_checkpoint_dir", "verify_checkpoint", "replay_from",
    "AutoCheckpoint", "StoredCheckpoint",
    "SqliteEventLog", "create_event_log",
]

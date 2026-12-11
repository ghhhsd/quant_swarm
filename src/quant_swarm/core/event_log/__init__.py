"""Event Log 包入口（append-only + 哈希链）。

v5.5 修正：本文件原为空，但 core/__init__.py 与 core/config.py 都从此处
导入 Event / EventLog / GLOBAL_EVENT_LOG，导致整个包导入失败、测试无法收集。
现补齐 re-export。
"""
from quant_swarm.core.event_log.event import Event
from quant_swarm.core.event_log.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core.event_log.query import EventQuery
from quant_swarm.core.event_log.chain_verifier import ChainVerifier
from quant_swarm.core.event_log.concurrency import EventLogLock, FileLock
from quant_swarm.core.event_log.checkpoint import (
    Checkpoint, CheckpointStore, CheckpointError, Projection,
    default_checkpoint_dir, verify_checkpoint, replay_from,
    AutoCheckpoint, StoredCheckpoint,
)
from quant_swarm.core.event_log.sqlite_event_log import (
    SqliteEventLog, GLOBAL_SQLITE_EVENT_LOG,
)

__all__ = [
    "Event", "EventLog", "GLOBAL_EVENT_LOG",
    "EventQuery", "ChainVerifier", "EventLogLock", "FileLock",
    "Checkpoint", "CheckpointStore", "CheckpointError", "Projection",
    "default_checkpoint_dir", "verify_checkpoint", "replay_from",
    "AutoCheckpoint", "StoredCheckpoint",
    "SqliteEventLog", "GLOBAL_SQLITE_EVENT_LOG",
]

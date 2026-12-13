"""Effect 级执行日志与只读重建（v6.26）。

- ExecutionState：从事件流 fold 出的执行状态投影（checkpoint 可加速）
- ExecutionJournal：effect 级幂等执行（命中读回 / 未命中执行落快照）
- JournalRebuilder：只读重建视图（类型层禁 append，零副作用）
"""
from quant_swarm.core.replay.execution_state import (
    ExecutionState, canonical_fp, step_key,
    EXECUTION_STATE_NAME, EXECUTION_STATE_VERSION,
)
from quant_swarm.core.replay.journal import (
    ExecutionJournal, JournalRebuilder, ReadOnlyEventLog,
    DEFAULT_AUTO_CHECKPOINT_INTERVAL,
)

__all__ = [
    "ExecutionState", "canonical_fp", "step_key",
    "EXECUTION_STATE_NAME", "EXECUTION_STATE_VERSION",
    "ExecutionJournal", "JournalRebuilder", "ReadOnlyEventLog",
    "DEFAULT_AUTO_CHECKPOINT_INTERVAL",
]

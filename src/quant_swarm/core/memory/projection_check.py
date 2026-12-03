"""投影位点校验（v5.5 增量4）：可失效缓存必须可被证伪。

增量位点是缓存，位点损坏会造成"静默的投影错误"。本模块提供
verify_projection：按抽样周期对同一事件流做全量重放，与增量投影结果
比对；不一致写 projection_checksum_mismatch 事件并强制 rebuild。
"""
from typing import Any, Callable, Optional
import hashlib

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core import events as flow_events


def state_checksum(state: Any) -> str:
    """对投影状态做稳定哈希（用于比对增量与全量结果）。"""
    if hasattr(state, "snapshot_state"):
        state = state.snapshot_state()
    if hasattr(state, "__dict__"):
        state = vars(state)
    if hasattr(state, "_asdict"):
        state = state._asdict()
    import json
    try:
        blob = json.dumps(state, sort_keys=True, default=str, ensure_ascii=False)
    except (TypeError, ValueError):
        blob = repr(state)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def verify_projection(projection: Any, event_log: Optional[EventLog] = None,
                      *, every_n_events: int = 100,
                      check_last_seq: Optional[int] = None,
                      rebuild_fn: Optional[Callable[[], None]] = None,
                      auto_rebuild: bool = True) -> bool:
    """校验增量投影与全量重放是否一致。

    触发条件：
    - projection.last_seq 与 event_log.size() 差 >= every_n_events（周期性抽样），或
    - 显式传入 check_last_seq（用于测试位点损坏场景）。

    返回 True 表示一致（或本次未触发校验）；False 表示检出不一致。

    不一致时：写 projection_checksum_mismatch 事件，并（默认）强制 rebuild。
    """
    log = event_log or getattr(projection, "event_log", GLOBAL_EVENT_LOG)
    incremental_seq = getattr(projection, "last_seq", None)
    if incremental_seq is None:
        return True
    current_seq = check_last_seq if check_last_seq is not None else log.size()
    # 位点领先于事件流本身就是不一致
    ahead = incremental_seq > current_seq
    stale = (current_seq - incremental_seq) >= every_n_events
    if not (ahead or stale or check_last_seq is not None):
        return True

    incremental_hash = state_checksum(projection)

    # 全量重放：用一个同类的新实例对同一事件流重建
    fresh = _rebuild_fresh(projection, log)
    fresh_hash = state_checksum(fresh) if fresh is not None else None

    if fresh_hash is not None and incremental_hash == fresh_hash and not ahead:
        # 一致：只推进位点（调用方下次从新位点继续）
        if hasattr(projection, "_last_seq"):
            projection._last_seq = current_seq
        return True

    mismatched = incremental_hash != fresh_hash or ahead
    if mismatched:
        log.append(flow_events.PROJECTION_CHECKSUM_MISMATCH, {
            "projection": type(projection).__name__,
            "last_seq": incremental_seq,
            "event_log_size": current_seq,
            "incremental_hash": incremental_hash,
            "full_replay_hash": fresh_hash or "",
        })
        if auto_rebuild and rebuild_fn is not None:
            rebuild_fn()
    return not mismatched


def _rebuild_fresh(projection: Any, log: EventLog) -> Any:
    """构造同类投影并对同一事件流全量重建。"""
    try:
        cls = type(projection)
        fresh = cls(event_log=log)
        if hasattr(fresh, "rebuild"):
            fresh.rebuild()
        return fresh
    except Exception:
        return None

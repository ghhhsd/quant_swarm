"""
查询接口（v3.1：按类型/时间查询）。
"""
from typing import Any, Dict, List, Optional

from quant_swarm.core.event_log.event import Event


class EventQuery:
    """事件查询器。"""

    @staticmethod
    def query(events: List[Event],
              event_type: Optional[str] = None,
              start_time: Optional[float] = None,
              end_time: Optional[float] = None,
              filter: Optional[Dict[str, Any]] = None,
              scope: Optional[Dict[str, Any]] = None) -> List[Event]:
        result = []
        for e in events:
            if event_type is not None and e.event_type != event_type:
                continue
            if start_time is not None and e.timestamp < start_time:
                continue
            if end_time is not None and e.timestamp > end_time:
                continue
            if filter and not all(
                e.payload.get(k) == v for k, v in filter.items()
            ):
                continue
            if scope and not e.in_scope(scope):
                continue
            result.append(e)
        return result

    @staticmethod
    def query_by_type(events: List[Event],
                      event_type: str) -> List[Event]:
        return [e for e in events if e.event_type == event_type]

    @staticmethod
    def query_by_time_range(events: List[Event],
                            start_time: float,
                            end_time: float) -> List[Event]:
        return [
            e for e in events
            if start_time <= e.timestamp <= end_time
        ]

    @staticmethod
    def query_latest(events: List[Event],
                     event_type: str) -> Optional[Event]:
        filtered = [e for e in events if e.event_type == event_type]
        return filtered[-1] if filtered else None
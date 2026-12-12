"""组合根事件日志工厂（白纸化）。

只有入口层（scripts / __main__ / 测试 fixture）调用这里创建事件日志；
业务组件不得自行创建事实源，更不得读取全局单例。
"""
from __future__ import annotations

from pathlib import Path
from typing import Union

from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog


def create_event_log(path: Union[str, Path] = "events.db") -> SqliteEventLog:
    """创建一次运行唯一的 SQLite 事实源实例。"""
    return SqliteEventLog(str(path))


__all__ = ["create_event_log"]

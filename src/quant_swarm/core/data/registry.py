"""
数据源注册表（v3.1 修正⑥：数据版本可追溯）。

关键设计：
1. 注册多个数据源。
2. 加载时记录版本。
3. 提供版本历史查询。
"""
from typing import Dict, List, Optional
import polars as pl

from core.data.source import DataSource, DataSourceError
from core.data.version import DataVersion
from core.event_log import EventLog, GLOBAL_EVENT_LOG


class DataSourceRegistry:
    """
    数据源注册表。
    """

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._sources: Dict[str, DataSource] = {}
        self._versions: Dict[str, List[DataVersion]] = {}

    def register(self, name: str, source: DataSource) -> None:
        if name in self._sources:
            raise ValueError(f"数据源 {name} 已注册")
        self._sources[name] = source
        self._versions[name] = []
        self.event_log.append("data_source_registered", {
            "name": name,
            "source_id": source.source_id(),
            "contract_hash": source.contract.content_hash(),
        })

    def load(self, name: str) -> pl.DataFrame:
        if name not in self._sources:
            raise DataSourceError(f"数据源 {name} 未注册")
        source = self._sources[name]
        df = source.load_and_validate()
        version = source.get_last_version()
        if version:
            self._versions[name].append(version)
        return df

    def get_versions(self, name: str) -> List[DataVersion]:
        return list(self._versions.get(name, []))

    def get_latest_version(self, name: str) -> Optional[DataVersion]:
        versions = self._versions.get(name, [])
        return versions[-1] if versions else None
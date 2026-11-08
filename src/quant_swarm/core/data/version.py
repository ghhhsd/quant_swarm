"""
数据版本管理（v3.1 修正⑥：事件溯源锚定）。

关键设计：
1. 每次数据加载产生版本号（文件哈希 / API 时间戳 / 快照 ID）。
2. 版本记录写入事件流。
3. 事件溯源时用数据版本锚定"当时用的是哪份数据"。
"""
from dataclasses import dataclass, asdict
from typing import Tuple


@dataclass(frozen=True)
class DataVersion:
    """数据版本。"""
    source_id: str
    version_hash: str
    row_count: int
    asset_count: int
    date_range: Tuple[str, str]
    contract_hash: str
    loaded_at: float

    def to_dict(self):
        return {
            "source_id": self.source_id,
            "version_hash": self.version_hash,
            "row_count": self.row_count,
            "asset_count": self.asset_count,
            "date_range": list(self.date_range),
            "contract_hash": self.contract_hash,
            "loaded_at": self.loaded_at,
        }
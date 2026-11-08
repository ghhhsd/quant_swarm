"""
数据版本（v3.1 修正⑥：事件溯源锚定）。
"""
from dataclasses import dataclass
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
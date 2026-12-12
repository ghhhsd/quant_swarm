"""研究侧唯一输入：面板值对象（中立包）。

Panel 不携带任何路径、源身份、布局信息，也不提供 join / 读盘 / 写盘能力——
研究侧拿到的就是一个已对齐、已过滤、自带产物身份的值对象。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

from quant_panel.artifact import Provenance


@dataclass
class Panel:
    """
    面板数据。

    - fields：{字段名: 面板矩阵 (T, A)}
    - dates / assets：时间轴与资产轴
    - contract_hash：数据契约哈希
    - artifact_id：产物版本（研究侧计数必须有产物身份）
    - provenance：产物来源性质（探索态不得计入 N）
    - tradable_mask：可交易性掩码 (T, A)，研究侧推导，产物不固化
    - industry：每资产行业标签（静态快照，可选）
    """

    fields: Dict[str, np.ndarray]
    dates: List[str]
    assets: List[str]
    contract_hash: str
    artifact_id: str = ""
    provenance: Provenance = Provenance.PUBLISHED
    tradable_mask: Optional[np.ndarray] = None
    industry: Optional[np.ndarray] = None

    def get(self, field_name: str) -> np.ndarray:
        if field_name not in self.fields:
            raise KeyError(f"字段 {field_name} 不在面板中")
        return self.fields[field_name]

    def shape(self) -> Tuple[int, int]:
        if not self.fields:
            return (0, 0)
        first = next(iter(self.fields.values()))
        return first.shape

    def slice(self, start: int, end: int) -> "Panel":
        """OOS 批次切片（保留产物身份）。"""
        return Panel(
            fields={k: v[start:end] for k, v in self.fields.items()},
            dates=self.dates[start:end],
            assets=self.assets,
            contract_hash=self.contract_hash,
            artifact_id=self.artifact_id,
            provenance=self.provenance,
            tradable_mask=(
                self.tradable_mask[start:end]
                if self.tradable_mask is not None else None
            ),
            industry=self.industry,
        )

    def to_dict(self) -> dict:
        return {
            "shape": list(self.shape()),
            "n_fields": len(self.fields),
            "date_range": (self.dates[0] if self.dates else None,
                           self.dates[-1] if self.dates else None),
            "contract_hash": self.contract_hash,
            "artifact_id": self.artifact_id,
            "provenance": self.provenance.value,
        }

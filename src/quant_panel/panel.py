"""研究侧唯一输入：面板值对象（中立包）。

Panel 不携带任何路径、源身份、布局信息，也不提供 join / 读盘 / 写盘能力——
研究侧拿到的就是一个已对齐、已过滤、自带产物身份的值对象。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

from quant_panel.artifact import Provenance
from quant_panel.tristate import Some, Missing, TriState, some, missing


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

    def get_tri(self, field_name: str) -> TriState[np.ndarray]:
        """三态读取（v2 §2.5）：区分「字段缺失」vs「空壳」vs「有值」。

        - 字段不存在 → `Missing("字段 X 不在面板")`（数据源没这个字段）；
        - 字段存在但无任何有效值（全 NaN）→ `Missing("字段 X 全空壳")`
          （源返回了字段名但数据是空壳，两种缺失是不同的失效链）；
        - 有至少一个有效值 → `Some(array)`。

        与 `get()`（字段缺失抛 KeyError）互补：`get` 是「确定要这个字段」的
        直接取值，`get_tri` 是「探测这个字段到底有没有 / 是不是空壳」的三态
        语义，供研究入口做覆盖度守卫——空壳字段不得静默参与计算。
        """
        if field_name not in self.fields:
            return missing(f"字段 {field_name} 不在面板")
        arr = self.fields[field_name]
        if arr.size == 0 or not np.any(np.isfinite(arr)):
            return missing(f"字段 {field_name} 全空壳（无有效值）")
        return some(arr)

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

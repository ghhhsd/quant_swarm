"""
面板预计算（v3.1 修正③：一次 pivot，多次复用）。

关键设计：
1. 一次 pivot 所有字段，缓存到 PanelData。
2. 所有因子共享面板，避免 N 次 pivot。
3. 面板形状：(T, A)。
4. 提供 OOS 批次切片接口。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
import numpy as np
import polars as pl

from quant_swarm.core.data import DEFAULT_DATA_CONTRACT


@dataclass
class PanelData:
    """
    面板数据。

    - fields：{字段名: 面板矩阵 (T, A)}
    - dates：日期列表
    - assets：资产列表
    - contract_hash：数据契约哈希
    """
    fields: Dict[str, np.ndarray]
    dates: List[str]
    assets: List[str]
    contract_hash: str

    def get(self, field_name: str) -> np.ndarray:
        if field_name not in self.fields:
            raise KeyError(f"字段 {field_name} 不在面板中")
        return self.fields[field_name]

    def shape(self) -> Tuple[int, int]:
        if not self.fields:
            return (0, 0)
        first = next(iter(self.fields.values()))
        return first.shape

    def slice(self, start: int, end: int) -> "PanelData":
        """OOS 批次切片。"""
        sliced_fields = {
            k: v[start:end] for k, v in self.fields.items()
        }
        return PanelData(
            fields=sliced_fields,
            dates=self.dates[start:end],
            assets=self.assets,
            contract_hash=self.contract_hash,
        )

    def to_dict(self):
        return {
            "shape": list(self.shape()),
            "n_fields": len(self.fields),
            "date_range": (self.dates[0] if self.dates else None,
                           self.dates[-1] if self.dates else None),
            "contract_hash": self.contract_hash,
        }


class PanelBuilder:
    """面板构建器。"""

    def __init__(self, contract=None):
        self.contract = contract or DEFAULT_DATA_CONTRACT

    def build(self, df: pl.DataFrame) -> PanelData:
        """从 long-format DataFrame 构建面板。"""
        time_field = self.contract.time_index_field
        asset_field = self.contract.asset_id_field

        dates = sorted(df[time_field].unique().to_list())
        assets = sorted(df[asset_field].unique().to_list())

        fields = {}
        df_columns = set(df.columns)
        for spec in self.contract.get_data_fields():
            field_name = spec.name
            # 契约是"允许字段全集"，实际数据可能是子集
            # （例如某数据源只提供价量、不提供财报）。跳过数据中缺失的字段。
            if field_name not in df_columns:
                continue
            pivot = df.pivot(
                values=field_name, index=time_field, on=asset_field,
            ).sort(time_field)
            data_cols = [c for c in pivot.columns if c != time_field]
            data_cols = sorted(data_cols)
            arr = np.array([
                pivot[c].to_numpy() for c in data_cols
            ]).T
            fields[field_name] = arr

        return PanelData(
            fields=fields,
            dates=[str(d) for d in dates],
            assets=assets,
            contract_hash=self.contract.content_hash(),
        )
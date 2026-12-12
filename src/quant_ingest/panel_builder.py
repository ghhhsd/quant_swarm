"""面板构建（生产侧）：long → wide pivot。

pivot 属数据整形，归生产侧；研究侧不持有 PanelBuilder。
可交易性掩码由研究侧按自身撮合假设推导（`core/backtest/tradable.py`），
产物不固化——同一份数据在不同撮合假设下可交易性不同。
"""
import numpy as np
import polars as pl

from quant_panel import Panel, DEFAULT_DATA_CONTRACT


class PanelBuilder:
    """把契约长表 pivot 成 (T, A) 面板。"""

    def __init__(self, contract=None):
        self.contract = contract or DEFAULT_DATA_CONTRACT

    def build(self, df: pl.DataFrame) -> Panel:
        """从 long-format DataFrame 构建面板。"""
        time_field = self.contract.time_index_field
        asset_field = self.contract.asset_id_field

        dates = sorted(df[time_field].unique().to_list())
        assets = sorted(df[asset_field].unique().to_list())

        fields = {}
        df_columns = set(df.columns)
        for spec in self.contract.get_data_fields():
            field_name = spec.name
            # 契约是"允许字段全集"，实际数据可能是子集，跳过缺失字段。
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

        industry = None
        if "industry" in df_columns:
            ind_map = {}
            for asset, ind in zip(
                df[asset_field].to_list(), df["industry"].to_list()
            ):
                if ind is not None and str(ind).strip() != "":
                    ind_map[asset] = str(ind)
            industry = np.array(
                [ind_map.get(a, "") for a in assets], dtype=object,
            )

        return Panel(
            fields=fields,
            dates=[str(d) for d in dates],
            assets=assets,
            contract_hash=self.contract.content_hash(),
            industry=industry,
        )

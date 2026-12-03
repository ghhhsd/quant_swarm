"""
财报 / 估值数据源（v5.4 多源特征接入）。

关键设计：
1. 财报是低频点披露数据，不是日频面板。
2. PIT（point-in-time）生死线：数据"当时是否可见"由 announce_date（披露日）
   决定，而不是 date（交易日 / 报告期）。若用报告期对齐，就会前视。
3. 继承 DataSource，覆盖 load 的 PIT 过滤：按 announce_date <= as_of 过滤。

为什么单独一个数据源而不是塞进 CSVDataSource：
- CSV/API 数据源按 time_index_field（date）做 PIT 截断，假设数据本身就是
  "当时可见"的日频面板。
- 财报数据里 date 是"交易日对齐日"（数据进入面板的日期），announce_date 是
  "财报真正披露的日期"。回测在 t 日只能用到 announce_date <= t 的财报。
"""
from typing import Callable, Dict, List, Optional, Any
import datetime as _dt
import hashlib

import polars as pl

from quant_swarm.core.data.source import DataSource, _coerce_contract_dtypes
from quant_swarm.core.data.contract import DataContract, DEFAULT_DATA_CONTRACT
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG


def _filter_by_announce_date(
    df: pl.DataFrame, as_of: Optional[str], announce_field: str
) -> pl.DataFrame:
    """
    按披露日做 PIT 过滤：仅保留 announce_date <= as_of 的记录。

    这是财报数据源区别于日频数据源的核心：不是按交易日 date 过滤，
    而是按披露日 announce_date 过滤，消除前视偏差。
    """
    if as_of is None:
        return df
    cutoff = _dt.date.fromisoformat(as_of)
    return df.filter(pl.col(announce_field) <= cutoff)


class FundamentalDataSource(DataSource):
    """
    财报 / 估值数据源（低频点披露，PIT 按 announce_date）。

    用法：
        source = FundamentalDataSource.from_dataframe(
            df, announce_field="announce_date",
        )
        panel = source.load(as_of="2024-10-01")  # 只用 10-01 前已披露的财报
    """

    def __init__(
        self,
        df: pl.DataFrame,
        contract: Optional[DataContract] = None,
        event_log: Optional[EventLog] = None,
        announce_field: str = "announce_date",
        source_id_str: str = "fundamental",
    ):
        super().__init__(contract, event_log)
        self._df = df
        self.announce_field = announce_field
        self._source_id = source_id_str

    @classmethod
    def from_dataframe(
        cls,
        df: pl.DataFrame,
        contract: Optional[DataContract] = None,
        event_log: Optional[EventLog] = None,
        announce_field: str = "announce_date",
        source_id_str: str = "fundamental",
    ) -> "FundamentalDataSource":
        return cls(
            df, contract=contract, event_log=event_log,
            announce_field=announce_field, source_id_str=source_id_str,
        )

    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        """
        加载 + 披露日 PIT 过滤。

        注意：这里用 announce_field（披露日）过滤，而不是父类的 date 过滤。
        """
        df = _coerce_contract_dtypes(self._df, self.contract)
        return _filter_by_announce_date(df, as_of, self.announce_field)

    def get_version_hash(self, df: pl.DataFrame) -> str:
        payload = (
            f"{self._source_id}|{df.height}|"
            f"{df[self.announce_field].min() if df.height else ''}"
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def source_id(self) -> str:
        return self._source_id

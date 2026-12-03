"""
离线数据导入管线（v5.7 真实数据接入：线下主体 + 增量预留）。

关键设计：
1. ColumnMapping：把外部文件列名（tushare 风格 trade_date/ts_code/open/...）
   映射到数据契约字段名（date/asset/close/...）。映射表可配置，换数据源
   只改映射不改管线。
2. IngestPipeline：raw 文件 → 列名映射 → 类型对齐 → 分区落盘到 L1
   （走 ParquetDataSource.write_partitioned，提交器保证原子 + 留事件）。
3. 增量预留：append=True 时把新数据与已落盘的 L1 分区合并后重写（当前
   数据量小可接受；真实规模下再优化为按分区追加）。

复权口径（默认假设，可覆盖）：
- 文件含 adj_factor 列 → 保留，returns 优先用文件里的 pct_chg/returns；
- 无 returns 列时，用 close 的日环比（后复权语义依赖文件是否已复权）。

为什么不做"随用随查"：
- 回测要求 PIT 静态快照 + 可重放（存储协议 §1）；实时数据无法保证历史
  某天数据与当时一致。真实源拉下来必须落盘为 L1 不可变分区。
"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import polars as pl

from quant_swarm.core.data.contract import DataContract, DEFAULT_DATA_CONTRACT
from quant_swarm.core.data.parquet_source import ParquetDataSource
from quant_swarm.core.data.layout import DataLayout
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import INGEST_COMPLETED

# =============================================================================
# 列名映射（外部文件 → 契约字段）
# =============================================================================

# tushare 风格日线列名 → 契约字段名。用户换数据源时改这张表即可。
TUSHARE_PRICE_MAPPING: Dict[str, str] = {
    "trade_date": "date",
    "ts_code": "asset",
    "code": "asset",
    "open": "open",
    "high": "high",
    "low": "low",
    "close": "close",
    "pre_close": "pre_close",
    "vol": "volume",
    "amount": "amount",
    "turnover_rate": "turnover",
    "pct_chg": "returns",        # 已含收益，直接映射为 returns
    "adj_factor": "adj_factor",
    "pe_ttm": "pe_ratio",
    "total_mv": "market_cap",
}

# 财报/估值风格列名（预留，第二批接入用）
FUNDAMENTAL_MAPPING: Dict[str, str] = {
    "ts_code": "asset",
    "ann_date": "announce_date",
    "end_date": "report_date",
    "roe": "roe",
    "grossprofit_margin": "gross_margin",
    "yoy_revenue": "yoy_revenue_growth",
}


@dataclass
class ColumnMapping:
    """外部列名 → 契约字段名的映射。"""
    mapping: Dict[str, str] = field(
        default_factory=lambda: dict(TUSHARE_PRICE_MAPPING)
    )

    def apply(self, df: pl.DataFrame) -> pl.DataFrame:
        """重命名匹配的列；未匹配的列保留原名（下游契约校验会处理）。"""
        renames = {
            src: dst for src, dst in self.mapping.items()
            if src in df.columns
        }
        if not renames:
            # v5.10：数据源已自行归一化成契约字段时直接透传（如 baostock /
            # 东财历史序列只含 date/asset + 扩展字段，没有 tushare 风格列名）。
            # 未知列仍硬报错，避免拼写错误被静默吞掉。
            from quant_swarm.core.data.contract import DEFAULT_DATA_CONTRACT
            known = set(DEFAULT_DATA_CONTRACT.get_field_names()) | {
                "report_date", "adj_factor",
            }
            if df.columns and all(c in known for c in df.columns):
                return df
            raise ValueError(
                f"未匹配到任何已知列名。文件列: {df.columns}；"
                f"映射键: {sorted(self.mapping.keys())}"
            )
        return df.rename(renames)


# =============================================================================
# 导入管线
# =============================================================================

@dataclass
class IngestResult:
    """导入结果。"""
    source_id: str
    parquet_dir: str
    n_rows: int
    n_partitions: int
    version_hash: str

    def to_dict(self):
        return {
            "source_id": self.source_id,
            "parquet_dir": self.parquet_dir,
            "n_rows": self.n_rows,
            "n_partitions": self.n_partitions,
            "version_hash": self.version_hash,
        }


class IngestPipeline:
    """
    离线数据导入管线。

    用法：
        layout = DataLayout(r"D:\\quant_data").ensure_dirs()
        pipeline = IngestPipeline(layout)
        result = pipeline.ingest_csv(
            raw_path=r"D:\\quant_data\\raw\\price.csv",
            source_id="price",
            mapping=ColumnMapping(),
        )
    """

    def __init__(self, layout: DataLayout,
                 contract: Optional[DataContract] = None,
                 event_log: Optional[EventLog] = None):
        self.layout = layout
        self.contract = contract or DEFAULT_DATA_CONTRACT
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def ingest_csv(self, raw_path: str, source_id: str,
                   mapping: Optional[ColumnMapping] = None,
                   batch_id: Optional[str] = None) -> IngestResult:
        """读 CSV → 映射 → 类型对齐 → 落盘 L1。"""
        mapping = mapping or ColumnMapping()
        df = pl.read_csv(
            raw_path, try_parse_dates=True,
            null_values=["", "NA", "N/A", "null", "None"],
        )
        return self._ingest(df, source_id, mapping, batch_id)

    def ingest_dataframe(self, df: pl.DataFrame, source_id: str,
                         mapping: Optional[ColumnMapping] = None,
                         batch_id: Optional[str] = None) -> IngestResult:
        """已有 DataFrame（如 API 增量拉取）→ 映射 → 落盘 L1。"""
        mapping = mapping or ColumnMapping()
        return self._ingest(df, source_id, mapping, batch_id)

    def _ingest(self, df: pl.DataFrame, source_id: str,
                mapping: ColumnMapping,
                batch_id: Optional[str]) -> IngestResult:
        # 1) 列名映射
        df = mapping.apply(df)

        # 2) 类型对齐（date→Date、浮点列→Float64），复用契约 dtype 强制
        from quant_swarm.core.data.source import _coerce_contract_dtypes
        df = _coerce_contract_dtypes(df, self.contract)

        # 3) 若无 returns 列，用 close 日环比生成（后复权语义依赖源文件）
        if "returns" not in df.columns and "close" in df.columns:
            df = df.sort([self.contract.time_index_field,
                          self.contract.asset_id_field])
            df = df.with_columns(
                (
                    pl.col("close")
                    / pl.col("close").shift(1).over(
                        self.contract.asset_id_field
                    )
                    - 1.0
                ).alias("returns")
            )

        # 4) 落盘 L1（走提交器，原子 + 留事件）
        parquet_dir = self.layout.source_parquet_dir(source_id)
        source = ParquetDataSource(
            str(parquet_dir), contract=self.contract,
            event_log=self.event_log,
        )
        batch_id = batch_id or f"{source_id}_ingest"
        source.write_partitioned(df, batch_id=batch_id)

        version_hash = source.get_version_hash(df)

        self.event_log.append(INGEST_COMPLETED, {
            "source_id": source_id,
            "raw_source": "dataframe",
            "n_rows": df.height,
            "n_partitions": df[self.contract.time_index_field].n_unique(),
            "version_hash": version_hash,
        })

        return IngestResult(
            source_id=source_id,
            parquet_dir=str(parquet_dir),
            n_rows=df.height,
            n_partitions=df[self.contract.time_index_field].n_unique(),
            version_hash=version_hash,
        )

    def load_parquet(self, source_id: str,
                     start_date: Optional[str] = None,
                     end_date: Optional[str] = None) -> pl.DataFrame:
        """从 L1 读回某数据源（供回测/主链路使用）。"""
        parquet_dir = self.layout.source_parquet_dir(source_id)
        source = ParquetDataSource(
            str(parquet_dir), contract=self.contract,
            event_log=self.event_log,
        )
        return source.load_lazy(
            start_date=start_date, end_date=end_date,
        ).collect()

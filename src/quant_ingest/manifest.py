"""
数据版本清单（v3.9：schema 演进的可追溯性）。

关键设计：
1. manifest 记录"这批数据的完整元信息"：字段列表、dtype、分区键、
   排序键、row_group 大小、数据日期范围、契约版本号。
2. manifest 的内容哈希纳入 get_version_hash(df)。
3. manifest 写入事件流（data_batch_committed 事件）。
4. 换契约列宽都没变也能检测到——因为 manifest 变了，哈希就变了。

为什么需要：
- Parquet schema 会漂。v1 有 6 字段、v3.5 加了 9 个特征，
  老 Parquet 没有 skewness_20 列，新代码按新契约读就断。
- 当前 get_version_hash(df) 只记了 df.height，换契约列宽都没变
  也检测不到，直接破坏可复现。
"""
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Any
import hashlib
import json
import time

import polars as pl

from quant_ingest.event_sink import EventSink
from quant_ingest.dtype_contract import EXPECTED_DTYPES

from quant_ingest.events import DATA_BATCH_COMMITTED

@dataclass(frozen=True)
class DataManifest:
    """
    数据版本清单。

    - fields：字段列表
    - dtypes：{字段名: dtype 字符串}
    - partition_key：分区键（如 "date"）
    - sort_keys：排序键（如 ["date", "asset"]）
    - row_group_size：row_group 大小
    - date_range：数据日期范围 (start, end)
    - asset_count：资产数
    - row_count：行数
    - contract_hash：数据契约哈希
    - parquet_version：Parquet 格式版本
    """
    fields: tuple
    dtypes: tuple           # tuple of (name, dtype_str) 对，便于哈希
    partition_key: Optional[str]
    sort_keys: tuple
    row_group_size: Optional[int]
    date_range: tuple
    asset_count: int
    row_count: int
    contract_hash: str
    parquet_version: str = "2.0"
    created_at: float = 0.0

    def content_hash(self) -> str:
        """
        manifest 的内容哈希。

        包含所有元信息，不含 created_at（时间戳不影响数据内容）。
        """
        payload = {
            "fields": list(self.fields),
            "dtypes": [list(d) for d in self.dtypes],
            "partition_key": self.partition_key,
            "sort_keys": list(self.sort_keys),
            "row_group_size": self.row_group_size,
            "date_range": list(self.date_range),
            "asset_count": self.asset_count,
            "row_count": self.row_count,
            "contract_hash": self.contract_hash,
            "parquet_version": self.parquet_version,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "fields": list(self.fields),
            "dtypes": [list(d) for d in self.dtypes],
            "partition_key": self.partition_key,
            "sort_keys": list(self.sort_keys),
            "row_group_size": self.row_group_size,
            "date_range": list(self.date_range),
            "asset_count": self.asset_count,
            "row_count": self.row_count,
            "contract_hash": self.contract_hash,
            "parquet_version": self.parquet_version,
            "created_at": self.created_at,
            "content_hash": self.content_hash(),
        }


class ManifestBuilder:
    """
    manifest 构建器。

    用法：
        builder = ManifestBuilder()
        manifest = builder.build(df, contract_hash, partition_key="date")
        version_hash = manifest.content_hash()
    """

    def __init__(self, event_log: EventSink):
        self.event_log = event_log
    def build(self, df: pl.DataFrame,
              contract_hash: str,
              partition_key: Optional[str] = "date",
              sort_keys: Optional[List[str]] = None,
              row_group_size: Optional[int] = None,
              parquet_version: str = "2.0") -> DataManifest:
        """从 DataFrame 构建 manifest。"""
        fields = tuple(df.columns)
        dtypes = tuple((name, str(dtype))
                       for name, dtype in df.schema.items())
        sort_keys = tuple(sort_keys or ["date", "asset"])

        # 日期范围
        date_range = (None, None)
        if "date" in df.columns and df.height > 0:
            date_range = (
                str(df["date"].min()),
                str(df["date"].max()),
            )

        # 资产数
        asset_count = 0
        if "asset" in df.columns:
            asset_count = df["asset"].n_unique()

        manifest = DataManifest(
            fields=fields,
            dtypes=dtypes,
            partition_key=partition_key,
            sort_keys=sort_keys,
            row_group_size=row_group_size,
            date_range=date_range,
            asset_count=asset_count,
            row_count=df.height,
            contract_hash=contract_hash,
            parquet_version=parquet_version,
            created_at=time.time(),
        )

        return manifest


def compute_version_hash(manifest: DataManifest,
                         df: pl.DataFrame) -> str:
    """
    计算数据版本哈希。

    = hash(manifest.content_hash() + df 内容的哈希)

    这样"换契约列宽都没变"也能检测到——因为 manifest 变了。

    v5.3 P0-1：df 内容哈希改为流式分块，避免 write_json() 全量序列化的
    内存峰值。实现内联在本模块（manifest_v2 已随 Q46 清理批次删除）。
    """
    df_hash = _stream_df_hash(df)
    combined = manifest.content_hash() + "|" + df_hash
    return hashlib.sha256(combined.encode()).hexdigest()


def _stream_df_hash(df: pl.DataFrame, chunk_rows: int = 100_000) -> str:
    """流式计算 DataFrame 内容哈希，避免全量 write_json() 的内存峰值。

    v5.3 P0-1：原实现 `hashlib.sha256(df.write_json().encode())` 会把整张表
    序列化成单一 JSON 字符串（真实数据数百万行时是数百 MB~GB 级内存），
    直接 OOM。改为逐 chunk 迭代：每批用 row_group 的 JSON 编码喂给增量
    hasher，内存占用与 chunk_rows 成正比，与总行数无关。

    确定性约束：相同内容（含列顺序、行顺序、dtype）→ 相同哈希；
    列顺序变化 → 哈希变化（列是内容的一部分）。
    """
    hasher = hashlib.sha256()
    schema_sig = json.dumps(
        [(name, str(dtype)) for name, dtype in df.schema.items()],
        sort_keys=False, ensure_ascii=False,
    )
    hasher.update(schema_sig.encode("utf-8"))
    hasher.update(b"\n")

    n = df.height
    for start in range(0, n, chunk_rows):
        chunk = df.slice(start, chunk_rows)
        hasher.update(chunk.write_json().encode("utf-8"))
        hasher.update(b"\n")
    return hasher.hexdigest()


@dataclass
class BatchCommitRecord:
    """
    批次提交记录（v3.9：坑 2 部分写原子性）。

    - batch_id：批次 ID
    - date_partitions：新增的日期分区列表
    - row_counts：每个分区的行数
    - content_hash：整批数据的哈希
    - manifest_hash：manifest 的哈希
    """
    batch_id: str
    date_partitions: List[str]
    row_counts: Dict[str, int]
    content_hash: str
    manifest_hash: str
    committed_at: float


class BatchCommitLog:
    """
    批次提交日志。

    关键设计：
    1. 提交清单写入事件流（data_batch_committed 事件），
       而非独立的清单文件。
    2. "部分写失败"可以通过"事件流有 data_batch_committed
       但 Parquet 文件不完整"来检测。
    3. 事件流是事实源，Parquet 是物化存储。
    """

    def __init__(self, event_log: EventSink):
        self.event_log = event_log
    def commit(self, batch_id: str,
               date_partitions: List[str],
               row_counts: Dict[str, int],
               content_hash: str,
               manifest_hash: str) -> BatchCommitRecord:
        """提交批次。"""
        record = BatchCommitRecord(
            batch_id=batch_id,
            date_partitions=date_partitions,
            row_counts=row_counts,
            content_hash=content_hash,
            manifest_hash=manifest_hash,
            committed_at=time.time(),
        )
        self.event_log.append(DATA_BATCH_COMMITTED, {
            "batch_id": record.batch_id,
            "date_partitions": record.date_partitions,
            "row_counts": record.row_counts,
            "content_hash": record.content_hash,
            "manifest_hash": record.manifest_hash,
            "committed_at": record.committed_at,
        })
        return record

    def get_committed_batches(self) -> List[BatchCommitRecord]:
        """获取所有已提交批次。"""
        records = []
        for event in self.event_log.query("data_batch_committed"):
            p = event.payload
            records.append(BatchCommitRecord(
                batch_id=p["batch_id"],
                date_partitions=p["date_partitions"],
                row_counts=p["row_counts"],
                content_hash=p["content_hash"],
                manifest_hash=p["manifest_hash"],
                committed_at=p["committed_at"],
            ))
        return records

    def is_batch_committed(self, batch_id: str) -> bool:
        """检查批次是否已提交。"""
        return any(r.batch_id == batch_id
                   for r in self.get_committed_batches())
"""
Parquet 数据源（v4.0：走提交器）。

关键变更：
1. write_partitioned 改为走 TwoPhaseCommitter，不再直接 write_parquet。
2. manifest 用 ManifestBuilderV2（含 runtime_fingerprint）。
3. 版本哈希用 compute_version_hash_v2。
"""
import hashlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import polars as pl

from quant_ingest.source import DataSource, DataSourceError, DataValidationError
from quant_panel import DataContract, DEFAULT_DATA_CONTRACT
from quant_ingest.dtype_contract import DTypeValidator
from quant_ingest.version import DataVersion
from quant_ingest.event_sink import EventSink
from quant_ingest.atomic_replace import TwoPhaseCommitter
from quant_ingest.manifest_v2 import (
    ManifestBuilderV2, DataManifestV2, compute_version_hash_v2,
)
from quant_ingest.events import APPEND_NOOP, DATA_APPENDED, DATA_BATCH_COMMITTED, DATA_LOADED


class ParquetDataSource(DataSource):
    """Parquet 数据源（v4.0）。"""

    def __init__(self, path: str,
                 contract: Optional[DataContract] = None,
                 *, event_log: EventSink,
                 partition_key: str = "date",
                 row_group_size: Optional[int] = None):
        super().__init__(contract, event_log=event_log)
        self.path = Path(path)
        self.partition_key = partition_key
        self.row_group_size = row_group_size
        self._dtype_validator = DTypeValidator()
        self._manifest_builder = ManifestBuilderV2()
        self._committer = TwoPhaseCommitter(
            target_dir=str(self.path),
            event_log=event_log,
        )

    def load(self) -> pl.DataFrame:
        return self.load_lazy().collect()

    def load_lazy(self, columns: Optional[List[str]] = None,
                  start_date: Optional[str] = None,
                  end_date: Optional[str] = None) -> pl.LazyFrame:
        if not self.path.exists():
            raise DataSourceError(f"路径不存在: {self.path}")

        if self.path.is_dir():
            pattern = str(self.path / f"{self.partition_key}=*" / "data.parquet")
            lazy = pl.scan_parquet(pattern, hive_partitioning=True)
        else:
            lazy = pl.scan_parquet(str(self.path))

        if columns is not None:
            lazy = lazy.select(columns)

        # 分区键可能是 Date（如 fused/market_daily 的 date=*），也可能是 String。
        # 直接拿字符串字面量比 Date 列会抛 InvalidOperationError，故先按实际 dtype 归一。
        if start_date is not None or end_date is not None:
            def _bound(value):
                if isinstance(value, str):
                    try:
                        value = date.fromisoformat(value)
                    except ValueError:
                        return pl.lit(value)
                return pl.lit(value)

            try:
                key_dtype = lazy.collect_schema().get(self.partition_key)
            except Exception:
                key_dtype = None
            if key_dtype is not None and key_dtype != pl.Date and not key_dtype.is_temporal():
                # 列非时间类型时保持原字符串语义
                _bound = lambda v: pl.lit(v)  # noqa: E731

            if start_date is not None:
                lazy = lazy.filter(pl.col(self.partition_key) >= _bound(start_date))
            if end_date is not None:
                lazy = lazy.filter(pl.col(self.partition_key) <= _bound(end_date))

        return lazy

    def load_and_validate(self) -> pl.DataFrame:
        df = self.load()
        self.validate(df)

        dtype_result = self._dtype_validator.validate(df.schema)
        if not dtype_result.ok:
            raise DataValidationError(dtype_result.reason)
        date_result = self._dtype_validator.validate_date_tz_naive(df)
        if not date_result.ok:
            raise DataValidationError(date_result.reason)
        null_result = self._dtype_validator.validate_null_consistency(df)
        if not null_result.ok:
            raise DataValidationError(null_result.reason)

        contract_hash = self.contract.content_hash()
        manifest = self._manifest_builder.build(
            df, contract_hash,
            partition_key=self.partition_key,
            row_group_size=self.row_group_size,
        )
        version_hash = compute_version_hash_v2(manifest, df)

        import time
        self._last_version = DataVersion(
            source_id=self.source_id(),
            version_hash=version_hash,
            row_count=df.height,
            asset_count=df["asset"].n_unique() if "asset" in df.columns else 0,
            date_range=manifest.date_range,
            contract_hash=contract_hash,
            loaded_at=time.time(),
        )
        self.event_log.append(DATA_LOADED, {
            "source_id": self.source_id(),
            "version_hash": version_hash,
            "manifest": manifest.to_dict(),
            "row_count": df.height,
        })
        return df

    def get_version_hash(self, df: pl.DataFrame) -> str:
        contract_hash = self.contract.content_hash()
        manifest = self._manifest_builder.build(
            df, contract_hash,
            partition_key=self.partition_key,
            row_group_size=self.row_group_size,
        )
        return compute_version_hash_v2(manifest, df)

    def source_id(self) -> str:
        return "parquet"

    def write_partitioned(self, df: pl.DataFrame,
                          batch_id: str = "batch_001") -> None:
        """按分区写入（v4.0：走两阶段提交器）。

        v5.3 P1-2：提交后追加 data_batch_committed 事件，携带数据版本
        （version_hash / contract_hash / runtime_fingerprint），兑现
        "L1 物化可从 L0 事件流重建版本锚点"的协议承诺。
        """
        if self.partition_key not in df.columns:
            raise ValueError(f"DataFrame 缺少分区键 {self.partition_key}")

        partitions = df.partition_by(self.partition_key, as_dict=True)

        with self._committer.stage(batch_id) as staging:
            for key, part_df in partitions.items():
                date_val = key[0] if isinstance(key, tuple) else key
                date_str = str(date_val)
                partition_name = f"{self.partition_key}={date_str}"
                staging.write_partition(partition_name, part_df)

            contract_hash = self.contract.content_hash()
            manifest = self._manifest_builder.build(
                df, contract_hash,
                partition_key=self.partition_key,
                row_group_size=self.row_group_size,
            )
            staging.set_manifest_hash(manifest.content_hash())

        # v5.3 P1-2：L1→L0 绑定。提交完成后，把数据版本引用写进事件流，
        # 使 L0 能追溯"这批 Parquet 由哪个数据版本/契约/运行时生成"。
        version_hash = compute_version_hash_v2(manifest, df)
        from quant_ingest.manifest_v2 import capture_runtime_fingerprint
        self.event_log.append(DATA_BATCH_COMMITTED, {
            "batch_id": batch_id,
            "source_id": self.source_id(),
            "data_version_hash": version_hash,
            "contract_hash": contract_hash,
            "manifest_hash": manifest.content_hash(),
            "runtime_fingerprint": capture_runtime_fingerprint().to_dict(),
            "n_partitions": len(partitions),
        })


    def append_partitioned(self, df: pl.DataFrame,
                           batch_id: str = "append") -> None:
        """
        追加式写入（v5.13 融合表增量）：只写目标目录里"不存在的日期分区"，
        已存在的分区跳过（不动旧数据），实现"每天增量追加"语义。

        与 write_partitioned 的区别：
        - write_partitioned：全量预检，任一目标分区已存在即整体 raise
          （分区级不可变，用于"同一 source 的所有股票必须一次写全"）。
        - append_partitioned：逐分区判断，已存在跳过、不存在写入，
          用于融合表的每日增量（新交易日数据追加，旧交易日不动）。

        跳过统计会写进事件流（n_skipped），保证追加动作可审计。
        """
        if self.partition_key not in df.columns:
            raise ValueError(f"DataFrame 缺少分区键 {self.partition_key}")

        partitions = df.partition_by(self.partition_key, as_dict=True)

        # 多进程安全（阶段 4）：「判分区是否已提交」与「stage 写入 + 提交」
        # 必须在同一把文件锁内完成。否则两个进程同时判某分区不存在、各自
        # 写入同一分区，提交器的 rename 会静默覆盖或留下部分提交中间态。
        # 锁是可重入的（_commit 内部复用同一把锁），不会死锁。
        with self._committer.lock():
            # 只保留目标目录尚不存在的分区（锁内判定，权威状态不漂移）
            to_write: Dict[str, pl.DataFrame] = {}
            skipped: List[str] = []
            for key, part_df in partitions.items():
                date_val = key[0] if isinstance(key, tuple) else key
                date_str = str(date_val)
                partition_name = f"{self.partition_key}={date_str}"
                if self._committer.is_partition_committed(partition_name):
                    skipped.append(date_str)
                else:
                    to_write[date_str] = part_df

            if not to_write:
                self.event_log.append(APPEND_NOOP, {
                    "batch_id": batch_id,
                    "source_id": self.source_id(),
                    "n_skipped": len(skipped),
                })
                return

            with self._committer.stage(batch_id) as staging:
                for date_str, part_df in to_write.items():
                    staging.write_partition(
                        f"{self.partition_key}={date_str}", part_df,
                    )

        version_hash = compute_version_hash_v2(
            self._manifest_builder.build(
                pl.concat(list(to_write.values()), how="vertical"),
                self.contract.content_hash(),
                partition_key=self.partition_key,
                row_group_size=self.row_group_size,
            ),
            pl.concat(list(to_write.values()), how="vertical"),
        )
        self.event_log.append(DATA_APPENDED, {
            "batch_id": batch_id,
            "source_id": self.source_id(),
            "data_version_hash": version_hash,
            "n_written": len(to_write),
            "n_skipped": len(skipped),
            "skipped_dates": skipped,
        })


def migrate_csv_to_parquet(csv_path: str,
                           parquet_dir: str,
                           contract: Optional[DataContract] = None,
                           batch_id: str = "migration_001",
                           *, event_log: EventSink) -> None:
    """CSV → Parquet 迁移（v4.0）。"""
    contract = contract or DEFAULT_DATA_CONTRACT
    csv_path = Path(csv_path)
    parquet_dir = Path(parquet_dir)

    df = pl.read_csv(csv_path, try_parse_dates=True)

    if "date" in df.columns and df.schema["date"] != pl.Date:
        df = df.with_columns(pl.col("date").cast(pl.Date))
    for col in ["returns", "close", "volume", "turnover",
                "pe_ratio", "market_cap", "adj_factor"]:
        if col in df.columns and df.schema[col] != pl.Float64:
            df = df.with_columns(pl.col(col).cast(pl.Float64))
    for col in ["is_suspended", "is_limit_up", "is_limit_down"]:
        if col in df.columns and df.schema[col] != pl.Boolean:
            df = df.with_columns(pl.col(col).cast(pl.Boolean))

    source = ParquetDataSource(str(parquet_dir), contract=contract,
                               event_log=event_log)
    source.write_partitioned(df, batch_id=batch_id)
"""
Manifest v2（v4.0：含 runtime_fingerprint）。

在 v3.9 的 DataManifest 基础上新增：
1. runtime_fingerprint：polars/numpy/scipy/python/模型快照。
2. manifest 哈希写入事件流（DATA_COMMIT 事件字段）。
3. 版本哈希用 manifest 哈希替代 df.height。
"""
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Any, Tuple
import hashlib
import json
import platform
import time

import numpy as np
import polars as pl
import scipy


@dataclass(frozen=True)
class RuntimeFingerprint:
    """
    运行时指纹。

    记录"生成数据时用的库版本"，用于检测"同样的数据 + 同样的契约
    但 polars 版本变了"的情况。
    """
    python_version: str
    polars_version: str
    numpy_version: str
    scipy_version: str
    platform_info: str

    def content_hash(self) -> str:
        return hashlib.sha256(
            json.dumps(asdict(self), sort_keys=True).encode()
        ).hexdigest()

    def to_dict(self) -> Dict[str, str]:
        return asdict(self)


def capture_runtime_fingerprint() -> RuntimeFingerprint:
    """捕获当前运行时指纹。"""
    return RuntimeFingerprint(
        python_version=platform.python_version(),
        polars_version=pl.__version__,
        numpy_version=np.__version__,
        scipy_version=scipy.__version__,
        platform_info=platform.platform(),
    )


@dataclass(frozen=True)
class DataManifestV2:
    """
    数据版本清单 v2。

    相比 v3.9 的 DataManifest，新增：
    - runtime_fingerprint
    - manifest 自身的哈希
    """
    fields: tuple
    dtypes: tuple
    partition_key: Optional[str]
    sort_keys: tuple
    row_group_size: Optional[int]
    date_range: tuple
    asset_count: int
    row_count: int
    contract_hash: str
    parquet_version: str
    runtime_fingerprint: RuntimeFingerprint
    created_at: float = 0.0

    def content_hash(self) -> str:
        """manifest 内容哈希（含 runtime_fingerprint）。"""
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
            "runtime_fingerprint": self.runtime_fingerprint.to_dict(),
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
            "runtime_fingerprint": self.runtime_fingerprint.to_dict(),
            "created_at": self.created_at,
            "content_hash": self.content_hash(),
        }


class ManifestBuilderV2:
    """Manifest v2 构建器。"""

    def __init__(self, fingerprint: Optional[RuntimeFingerprint] = None):
        self.fingerprint = fingerprint or capture_runtime_fingerprint()

    def build(self, df: pl.DataFrame, contract_hash: str,
              partition_key: Optional[str] = "date",
              sort_keys: Optional[List[str]] = None,
              row_group_size: Optional[int] = None,
              parquet_version: str = "2.0") -> DataManifestV2:
        """从 DataFrame 构建 manifest v2。"""
        fields = tuple(df.columns)
        dtypes = tuple((name, str(dtype))
                       for name, dtype in df.schema.items())
        sort_keys = tuple(sort_keys or ["date", "asset"])

        date_range = (None, None)
        if "date" in df.columns and df.height > 0:
            date_range = (
                str(df["date"].min()),
                str(df["date"].max()),
            )

        asset_count = 0
        if "asset" in df.columns:
            asset_count = df["asset"].n_unique()

        return DataManifestV2(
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
            runtime_fingerprint=self.fingerprint,
            created_at=time.time(),
        )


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
    # 列名与 dtype 进哈希（schema 是内容的一部分，与 write_json 语义一致）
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


def compute_version_hash_v2(manifest: DataManifestV2,
                            df: pl.DataFrame) -> str:
    """
    版本哈希 v2。

    = hash(manifest.content_hash() + df 内容的哈希)
    """
    df_hash = _stream_df_hash(df)
    combined = manifest.content_hash() + "|" + df_hash
    return hashlib.sha256(combined.encode()).hexdigest()
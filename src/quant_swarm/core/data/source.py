"""
真实数据源（v3.1 修正⑥：抽象基类 + 实现清单）。

关键设计：
1. 抽象基类 DataSource 显式声明接口。
2. 提供默认的 validate()（按契约校验）。
3. 提供版本管理（load_and_validate 自动记录版本）。
4. 实现清单写明"接入真实数据时需要做什么"。

真实数据接入清单（实现 DataSource 时需要做）：
- [ ] load()：从数据源（CSV / Parquet / 数据库 / API）读取
- [ ] get_version_hash()：产生数据版本号
- [ ] source_id()：数据源标识
- [ ] 时间索引对齐：确保 time_index_field 是排序的日期序列
- [ ] 资产对齐：确保每个日期的资产集合一致
- [ ] 缺失值处理：按契约的 missing_policy 处理
- [ ] 异常处理：数据源不可用时的降级策略
"""
from abc import ABC, abstractmethod
from typing import Dict, Any, Optional, List, Callable
import datetime as _dt
import hashlib
import json
import time
import urllib.request

import numpy as np
import polars as pl

from quant_swarm.core.data.contract import DataContract, DEFAULT_DATA_CONTRACT
from quant_swarm.core.data.version import DataVersion
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import DATA_EXTRA_FIELDS, DATA_LOADED

class DataSourceError(Exception):
    """数据源异常。"""
    pass


class DataValidationError(DataSourceError):
    """数据校验异常。"""
    pass


def _coerce_contract_dtypes(
    df: pl.DataFrame, contract: DataContract
) -> pl.DataFrame:
    """把 long-format DataFrame 的列类型对齐到数据契约。"""
    casts = []
    for spec in contract.fields:
        if spec.name not in df.columns:
            continue
        if spec.dtype == "date":
            # polars 2.x 移除了 String→Date 的直接 cast，必须走 str.to_date。
            # 现有源（腾讯/baostock）自身已转 Date，走原分支；FTShare 等
            # API 返回字符串日期（YYYY-MM-DD / YYYYMMDD）走新分支。
            col = pl.col(spec.name)
            if df.schema[spec.name] == pl.Utf8:
                # 两种常见格式：ISO（2026-11-27，FTShare）与紧凑（20261127，
                # 东财/tushare）。先试 ISO，为空再试紧凑，都不匹配则 null。
                iso = col.str.to_date(format="%Y-%m-%d", strict=False)
                compact = col.str.to_date(format="%Y%m%d", strict=False)
                expr = pl.when(iso.is_not_null()).then(iso).otherwise(compact)
            else:
                expr = col.cast(pl.Date, strict=False)
        elif spec.dtype == "string":
            expr = pl.col(spec.name).cast(pl.Utf8, strict=False)
        elif spec.dtype in ("float64", "float32", "int64"):
            expr = (
                pl.when(pl.col(spec.name).cast(pl.Utf8).str.strip_chars() == "")
                .then(None)
                .otherwise(pl.col(spec.name).cast(pl.Float64, strict=False))
            )
            if spec.dtype == "int64":
                expr = expr.cast(pl.Int64, strict=False)
        else:
            continue
        casts.append(expr.alias(spec.name))
    return df.with_columns(casts) if casts else df


def _filter_as_of(
    df: pl.DataFrame, as_of: Optional[str], time_field: str
) -> pl.DataFrame:
    """按 as_of 做 PIT 过滤：仅保留 date <= as_of 的记录。"""
    if as_of is None:
        return df
    cutoff = _dt.date.fromisoformat(as_of)
    return df.filter(pl.col(time_field) <= cutoff)


class DataSource(ABC):
    """
    数据源抽象基类。

    真实数据接入时，继承此类并实现 3 个抽象方法。
    """

    def __init__(self, contract: Optional[DataContract] = None,
                 event_log: Optional[EventLog] = None):
        self.contract = contract or DEFAULT_DATA_CONTRACT
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._last_version: Optional[DataVersion] = None

    @abstractmethod
    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        """加载数据。返回 long-format DataFrame；as_of 用于 PIT 截断。"""
        ...

    @abstractmethod
    def get_version_hash(self, df: pl.DataFrame) -> str:
        """计算数据版本哈希。"""
        ...

    @abstractmethod
    def source_id(self) -> str:
        """数据源标识。"""
        ...

    def validate(self, df: pl.DataFrame) -> None:
        """
        按契约校验数据。

        默认实现：
        - 字段名匹配
        - 时间索引排序
        - 资产集合一致
        - 值域校验
        """
        # 1) 字段名校验
        #    必需字段（required=True，含索引 + 核心价量）缺失 → 硬报错；
        #    多源扩展字段（required=False，估值/财报/资金流）缺失 → 宽容。
        contract_fields = set(self.contract.get_field_names())
        df_fields = set(df.columns)
        required_fields = {
            f.name for f in self.contract.fields if f.required
        }
        missing_required = required_fields - df_fields
        extra = df_fields - contract_fields
        if missing_required:
            raise DataValidationError(f"缺少必需字段: {missing_required}")
        if extra:
            self.event_log.append(DATA_EXTRA_FIELDS, {
                "source_id": self.source_id(),
                "extra_fields": list(extra),
            })

        # 2) 时间索引排序
        time_field = self.contract.time_index_field
        if not df[time_field].is_sorted():
            raise DataValidationError(
                f"时间索引 {time_field} 未排序"
            )

        # 3) 资产集合一致
        asset_field = self.contract.asset_id_field
        asset_counts = df.group_by(time_field).agg(
            pl.col(asset_field).count().alias("n")
        )
        unique_counts = asset_counts["n"].unique().to_list()
        if len(unique_counts) > 1:
            raise DataValidationError(
                f"每个日期的资产数不一致: {unique_counts[:5]}..."
            )

        # 4) 值域校验（仅校验数据中实际存在的字段）
        for spec in self.contract.get_data_fields():
            if spec.name not in df.columns:
                continue  # 扩展字段缺失时跳过值域校验
            if spec.min_value is None and spec.max_value is None:
                continue
            col = df[spec.name]
            if spec.min_value is not None:
                min_val = col.min()
                if min_val is not None and min_val < spec.min_value:
                    raise DataValidationError(
                        f"字段 {spec.name} 最小值 {min_val} < {spec.min_value}"
                    )
            if spec.max_value is not None:
                max_val = col.max()
                if max_val is not None and max_val > spec.max_value:
                    raise DataValidationError(
                        f"字段 {spec.name} 最大值 {max_val} > {spec.max_value}"
                    )

    def load_and_validate(self, as_of: Optional[str] = None) -> pl.DataFrame:
        """加载 + PIT 过滤 + 校验 + 记录版本。"""
        df = self.load() if as_of is None else self.load(as_of=as_of)
        df = _filter_as_of(df, as_of, self.contract.time_index_field)
        self.validate(df)
        version_hash = self.get_version_hash(df)
        time_field = self.contract.time_index_field
        asset_field = self.contract.asset_id_field
        date_range = (
            str(df[time_field].min()),
            str(df[time_field].max()),
        )
        self._last_version = DataVersion(
            source_id=self.source_id(),
            version_hash=version_hash,
            row_count=df.height,
            asset_count=df[asset_field].n_unique(),
            date_range=date_range,
            contract_hash=self.contract.content_hash(),
            loaded_at=time.time(),
        )
        self.event_log.append(DATA_LOADED, self._last_version.to_dict())
        return df

    def get_last_version(self) -> Optional[DataVersion]:
        return self._last_version


# =============================================================================
# 实现桩：CSV 本地数据源
# =============================================================================

class CSVDataSource(DataSource):
    """
    CSV 本地数据源（实现桩）。

    真实部署时：
    - 修改 path 为真实 CSV 路径
    - 修改 get_version_hash() 为文件哈希
    - 修改 load() 为 pl.read_csv(path)
    """

    def __init__(self, path: str,
                 contract: Optional[DataContract] = None,
                 event_log: Optional[EventLog] = None):
        super().__init__(contract, event_log)
        self.path = path

    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        df = pl.read_csv(
            self.path, try_parse_dates=True,
            null_values=["", "NA", "N/A", "null", "None"],
        )
        df = _coerce_contract_dtypes(df, self.contract)
        return _filter_as_of(df, as_of, self.contract.time_index_field)

    def get_version_hash(self, df: pl.DataFrame) -> str:
        payload = f"{self.path}|{df.height}|{df[self.contract.time_index_field].min()}"
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def source_id(self) -> str:
        return "csv_local"


# =============================================================================
# 实现桩：API 数据源
# =============================================================================

class APIDataSource(DataSource):
    """
    API 数据源（实现桩）。

    真实部署时：
    - 修改 api_endpoint / api_key
    - 实现 load() 的 API 调用
    - 实现 get_version_hash() 的 API 时间戳
    """

    def __init__(self, api_endpoint: str, api_key: str,
                 contract: Optional[DataContract] = None,
                 event_log: Optional[EventLog] = None,
                 fetcher: Optional[Callable[[str, str], Any]] = None):
        super().__init__(contract, event_log)
        self.api_endpoint = api_endpoint
        self.api_key = api_key
        self.fetcher = fetcher

    def _fetch(self) -> Any:
        if self.fetcher is not None:
            return self.fetcher(self.api_endpoint, self.api_key)
        req = urllib.request.Request(
            self.api_endpoint,
            headers={"Authorization": f"Bearer {self.api_key}",
                     "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def load(self, as_of: Optional[str] = None) -> pl.DataFrame:
        payload = self._fetch()
        if isinstance(payload, dict):
            payload = payload.get("data", payload.get("rows", []))
        if not isinstance(payload, list):
            raise DataSourceError("API 返回不是记录数组")
        df = pl.DataFrame(payload) if payload else pl.DataFrame(
            schema={spec.name: pl.Utf8 for spec in self.contract.fields}
        )
        df = _coerce_contract_dtypes(df, self.contract)
        return _filter_as_of(df, as_of, self.contract.time_index_field)

    def get_version_hash(self, df: pl.DataFrame) -> str:
        payload = f"{self.api_endpoint}|{df.height}"
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def source_id(self) -> str:
        return "api_remote"
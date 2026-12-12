# 数据契约参考

## 1. 契约结构

数据契约是 `DataContract` dataclass，定义在中立包 `quant_panel/contract.py`（生产侧与研究侧共用，不经任何 shim）。

```python
@dataclass(frozen=True)
class DataContract:
    contract_id: str
    version: str
    time_index_field: str
    asset_id_field: str
    fields: Tuple[FieldSpec, ...]
    alignment_rule: str = "time_asset"
    description: str = ""
```

## 2. 字段规格

每个字段是 `FieldSpec`：

```python
@dataclass(frozen=True)
class FieldSpec:
    name: str
    dtype: str              # "float64" / "int64" / "date" / "string"
    missing_policy: str     # "drop" / "ffill" / "zero" / "nan" / "interpolate"
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    description: str = ""
```

## 3. 默认契约字段

| 字段 | 类型 | 缺失策略 | 值域 | 描述 |
|---|---|---|---|---|
| date | date | — | — | 交易日（时间索引） |
| asset | string | — | — | 资产标识 |
| returns | float64 | nan | — | 日收益率 |
| close | float64 | ffill | >= 0 | 收盘价 |
| volume | float64 | zero | >= 0 | 成交量 |
| turnover | float64 | zero | >= 0 | 换手率 |
| pe_ratio | float64 | nan | — | 市盈率（可为负） |
| market_cap | float64 | nan | >= 0 | 市值 |

## 4. 对齐规则

- `time_asset`：每个日期有相同的资产集合（标准面板数据）。
- `time_only`：只要求时间索引排序，资产集合可以不一致（罕见）。

## 5. 缺失策略

| 策略 | 行为 | 适用场景 |
|---|---|---|
| `drop` | 删除该行 | 关键字段缺失，无法修复 |
| `ffill` | 前向填充 | 价格类（收盘价） |
| `zero` | 填零 | 成交量类（无交易=0） |
| `nan` | 保留 NaN | 收益率、PE（下游处理） |
| `interpolate` | 线性插值 | 平滑数据（留待 v4.0） |

## 6. 使用方式

```python
from quant_panel import DEFAULT_DATA_CONTRACT, get_field_types

# 获取字段名
names = DEFAULT_DATA_CONTRACT.get_field_names()

# 获取数据字段（非索引）
data_fields = DEFAULT_DATA_CONTRACT.get_data_fields()

# 获取字段类型（兼容旧 DATA_CONTRACT）
types = get_field_types(DEFAULT_DATA_CONTRACT)

# 获取单个字段
spec = DEFAULT_DATA_CONTRACT.get_field("returns")
```

## 7. 扩展契约

```python
from quant_panel import DataContract, FieldSpec

custom = DataContract(
    contract_id="custom_v1",
    version="1.0.0",
    time_index_field="date",
    asset_id_field="asset",
    fields=(
        FieldSpec("date", "date"),
        FieldSpec("asset", "string"),
        FieldSpec("returns", "float64", missing_policy="nan"),
        # ... 自定义字段
    ),
)
```

**纪律**：契约修改必须伴随版本号变更 + 事件流记录（`ConfigVersionManager.register_update`）。

## 8. 真实数据源接入

实现 `DataSource` 抽象基类（`quant_ingest/source.py`）的 3 个抽象方法：

```python
from quant_ingest import DataSource
import polars as pl

class MyDataSource(DataSource):
    def load(self) -> pl.DataFrame:
        # 从 CSV / Parquet / API 读取
        ...

    def get_version_hash(self, df: pl.DataFrame) -> str:
        # 文件哈希 / API 时间戳 / 快照 ID
        ...

    def source_id(self) -> str:
        return "my_source"
```

**接入清单**：

- [ ] `load()`：从数据源读取
- [ ] `get_version_hash()`：产生数据版本号
- [ ] `source_id()`：数据源标识
- [ ] 时间索引对齐：确保 `time_index_field` 是排序的日期序列
- [ ] 资产对齐：确保每个日期的资产集合一致
- [ ] 缺失值处理：按契约的 `missing_policy` 处理
"""真实数据源接口桩测试。"""
import pytest

from quant_swarm.core.data import (
    DataSource, DataSourceRegistry, CSVDataSource, APIDataSource,
    DataValidationError, generate_synthetic_data, ParquetDataSource,
)
from quant_swarm.core.event_log import SqliteEventLog


class MockDataSource(DataSource):
    def __init__(self, df, event_log):
        super().__init__(event_log=event_log)
        self._df = df

    def load(self):
        return self._df.clone()

    def get_version_hash(self, df):
        return f"mock_{df.height}"

    def source_id(self):
        return "mock"


def test_load_and_validate(tmp_event_log, ):
    df = generate_synthetic_data(300, 20, seed=42)
    source = MockDataSource(df, event_log=tmp_event_log)
    loaded = source.load_and_validate()
    assert loaded.height == df.height
    version = source.get_last_version()
    assert version.row_count == df.height
    assert version.asset_count == 20


def test_validation_missing_field(tmp_event_log, ):
    df = generate_synthetic_data(100, 10, seed=42).drop("returns")
    source = MockDataSource(df, event_log=tmp_event_log)
    with pytest.raises(DataValidationError) as exc_info:
        source.load_and_validate()
    assert "returns" in str(exc_info.value)


def test_validation_unsorted(tmp_event_log, ):
    df = generate_synthetic_data(100, 10, seed=42).sort(
        ["date", "asset"], descending=[True, False])
    source = MockDataSource(df, event_log=tmp_event_log)
    with pytest.raises(DataValidationError) as exc_info:
        source.load_and_validate()
    assert "未排序" in str(exc_info.value)


def test_registry(tmp_event_log, ):
    df = generate_synthetic_data(200, 10, seed=42)
    registry = DataSourceRegistry(event_log=tmp_event_log)
    registry.register("mock", MockDataSource(df, event_log=tmp_event_log))
    loaded = registry.load("mock")
    assert loaded.height == df.height
    assert registry.get_latest_version("mock") is not None


def test_registry_duplicate(tmp_event_log, ):
    df = generate_synthetic_data(200, 10, seed=42)
    registry = DataSourceRegistry(event_log=tmp_event_log)
    registry.register("mock", MockDataSource(df, event_log=tmp_event_log))
    with pytest.raises(ValueError):
        registry.register("mock", MockDataSource(df, event_log=tmp_event_log))


def test_csv_load_and_as_of(tmp_event_log, tmp_path):
    df = generate_synthetic_data(120, 10, seed=7)
    path = tmp_path / "panel.csv"
    df.write_csv(path)
    source = CSVDataSource(str(path), event_log=tmp_event_log)
    loaded = source.load()
    assert loaded.height == df.height
    assert loaded.schema["date"] == df.schema["date"]
    cutoff = str(df["date"].sort().to_list()[60])
    truncated = source.load(as_of=cutoff)
    assert 0 < truncated.height < df.height


def test_api_load_with_fetcher(tmp_event_log, ):
    df = generate_synthetic_data(120, 10, seed=11)
    records = df.to_dicts()
    source = APIDataSource(
        "https://api.example.com/panel", "key123",
        fetcher=lambda endpoint, key: {"data": records},
        event_log=tmp_event_log,
    )
    loaded = source.load()
    assert loaded.height == df.height
    assert set(loaded.columns) == set(df.columns)


def test_parquet_write_binds_l0(tmp_path):
    """v5.3 P1-2：Parquet 提交后，事件流里有 data_batch_committed 版本锚点。

    验证 L1→L0 绑定：提交事件携带 data_version_hash / contract_hash /
    runtime_fingerprint，使 L0 能追溯这批物化数据的版本。
    """
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    df = generate_synthetic_data(120, 10, seed=3)
    parquet_dir = tmp_path / "panel"

    source = ParquetDataSource(str(parquet_dir), event_log=log)
    source.write_partitioned(df, batch_id="batch_l1_l0")

    # 事件流里应有 data_batch_committed，且携带版本引用
    commits = log.query("data_batch_committed")
    assert len(commits) == 1
    payload = commits[0].payload
    assert payload["batch_id"] == "batch_l1_l0"
    assert payload["data_version_hash"]
    assert payload["contract_hash"]
    assert payload["manifest_hash"]
    assert "runtime_fingerprint" in payload
    assert payload["n_partitions"] > 0
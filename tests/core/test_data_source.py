"""真实数据源接口桩测试。"""
import pytest

from core.data import (
    DataSource, DataSourceRegistry, CSVDataSource, APIDataSource,
    DataValidationError, generate_synthetic_data,
)


class MockDataSource(DataSource):
    def __init__(self, df):
        super().__init__()
        self._df = df

    def load(self):
        return self._df.clone()

    def get_version_hash(self, df):
        return f"mock_{df.height}"

    def source_id(self):
        return "mock"


def test_load_and_validate():
    df = generate_synthetic_data(300, 20, seed=42)
    source = MockDataSource(df)
    loaded = source.load_and_validate()
    assert loaded.height == df.height
    version = source.get_last_version()
    assert version.row_count == df.height
    assert version.asset_count == 20


def test_validation_missing_field():
    df = generate_synthetic_data(100, 10, seed=42).drop("returns")
    source = MockDataSource(df)
    with pytest.raises(DataValidationError) as exc_info:
        source.load_and_validate()
    assert "returns" in str(exc_info.value)


def test_validation_unsorted():
    df = generate_synthetic_data(100, 10, seed=42).sort(
        ["date", "asset"], descending=[True, False])
    source = MockDataSource(df)
    with pytest.raises(DataValidationError) as exc_info:
        source.load_and_validate()
    assert "未排序" in str(exc_info.value)


def test_registry():
    df = generate_synthetic_data(200, 10, seed=42)
    registry = DataSourceRegistry()
    registry.register("mock", MockDataSource(df))
    loaded = registry.load("mock")
    assert loaded.height == 200
    assert registry.get_latest_version("mock") is not None


def test_registry_duplicate():
    df = generate_synthetic_data(200, 10, seed=42)
    registry = DataSourceRegistry()
    registry.register("mock", MockDataSource(df))
    with pytest.raises(ValueError):
        registry.register("mock", MockDataSource(df))


def test_csv_stub():
    source = CSVDataSource("/tmp/test.csv")
    with pytest.raises(NotImplementedError):
        source.load()


def test_api_stub():
    source = APIDataSource("https://api.example.com", "key123")
    with pytest.raises(NotImplementedError):
        source.load()
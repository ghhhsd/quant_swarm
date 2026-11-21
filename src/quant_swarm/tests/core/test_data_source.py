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
    assert loaded.height == df.height
    assert registry.get_latest_version("mock") is not None


def test_registry_duplicate():
    df = generate_synthetic_data(200, 10, seed=42)
    registry = DataSourceRegistry()
    registry.register("mock", MockDataSource(df))
    with pytest.raises(ValueError):
        registry.register("mock", MockDataSource(df))


def test_csv_load_and_as_of(tmp_path):
    df = generate_synthetic_data(120, 10, seed=7)
    path = tmp_path / "panel.csv"
    df.write_csv(path)
    source = CSVDataSource(str(path))
    loaded = source.load()
    assert loaded.height == df.height
    assert loaded.schema["date"] == df.schema["date"]
    cutoff = str(df["date"].sort().to_list()[60])
    truncated = source.load(as_of=cutoff)
    assert 0 < truncated.height < df.height


def test_api_load_with_fetcher():
    df = generate_synthetic_data(120, 10, seed=11)
    records = df.to_dicts()
    source = APIDataSource(
        "https://api.example.com/panel", "key123",
        fetcher=lambda endpoint, key: {"data": records},
    )
    loaded = source.load()
    assert loaded.height == df.height
    assert set(loaded.columns) == set(df.columns)
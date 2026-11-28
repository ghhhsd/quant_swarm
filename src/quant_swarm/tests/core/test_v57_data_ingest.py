"""v5.7 真实数据接入：落盘布局 + 离线导入 + 主链路桥接测试。"""
import pytest

from core.data import (
    DataLayout, IngestPipeline, ColumnMapping,
    TUSHARE_PRICE_MAPPING, DEFAULT_DATA_ROOT,
    generate_synthetic_data,
)
from orchestration import load_panel_from_parquet, build_orchestrator_panel
from orchestration.contract import ResearchContext


def _ingest(tmp_path, n_days=150, n_assets=12, seed=7):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(n_days, n_assets, seed=seed)
    result = IngestPipeline(layout).ingest_dataframe(df, source_id="price")
    return layout, result


# --- DataLayout ---

def test_data_layout_default_root_is_d_drive():
    layout = DataLayout()
    assert str(layout.root).startswith("D:")
    assert layout.raw_dir.name == "raw"
    assert layout.parquet_dir.name == "parquet"
    assert layout.events_dir.name == "events"


def test_data_layout_ensure_dirs(tmp_path):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    assert layout.raw_dir.exists()
    assert layout.parquet_dir.exists()
    assert layout.events_dir.exists()


def test_data_layout_source_parquet_dir(tmp_path):
    layout = DataLayout(str(tmp_path))
    assert layout.source_parquet_dir("price").name == "price"


# --- ColumnMapping ---

def test_column_mapping_tushare_style(tmp_path):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(120, 10, seed=1)
    # 转 tushare 风格列名，验证映射
    rename = {
        "date": "trade_date", "asset": "ts_code", "close": "close",
        "volume": "vol", "turnover": "turnover",
        "pe_ratio": "pe_ttm", "market_cap": "total_mv",
    }
    tdf = df.rename(rename)
    mapped = ColumnMapping().apply(tdf)
    assert "date" in mapped.columns
    assert "asset" in mapped.columns
    assert "pe_ratio" in mapped.columns  # pe_ttm -> pe_ratio
    assert "market_cap" in mapped.columns  # total_mv -> market_cap


def test_column_mapping_no_match_raises():
    import polars as pl
    df = pl.DataFrame({"foo": [1, 2], "bar": [3, 4]})
    with pytest.raises(ValueError):
        ColumnMapping().apply(df)


# --- IngestPipeline ---

def test_ingest_csv_and_load_parquet(tmp_path):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(120, 10, seed=1)
    rename = {
        "date": "trade_date", "asset": "ts_code", "close": "close",
        "volume": "vol", "turnover": "turnover",
        "pe_ratio": "pe_ttm", "market_cap": "total_mv",
    }
    csv_path = layout.raw_dir / "price.csv"
    df.rename(rename).write_csv(str(csv_path))

    pipeline = IngestPipeline(layout)
    result = pipeline.ingest_csv(str(csv_path), source_id="price")
    assert result.n_rows == df.height
    assert result.n_partitions > 0
    assert result.version_hash

    loaded = pipeline.load_parquet("price")
    assert loaded.height == df.height
    assert "returns" in loaded.columns  # 由 close 日环比自动计算


def test_ingest_computes_returns_from_close(tmp_path):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(120, 10, seed=2)
    # 去掉 returns 列，验证 ingest 用 close 日环比补 returns
    df = df.drop("returns")
    result = IngestPipeline(layout).ingest_dataframe(df, source_id="price")
    loaded = IngestPipeline(layout).load_parquet("price")
    assert "returns" in loaded.columns
    assert loaded["returns"].null_count() < loaded.height  # 首日 NaN 正常


# --- 主链路桥接 ---

def test_load_panel_from_parquet(tmp_path):
    layout, result = _ingest(tmp_path)
    loaded = load_panel_from_parquet("price", layout=layout)
    assert loaded.source_id == "price"
    assert loaded.n_dates == 150
    assert loaded.n_assets == 12
    assert loaded.data_version_hash
    assert loaded.panel.shape() == (150, 12)


def test_build_orchestrator_panel(tmp_path):
    layout, _ = _ingest(tmp_path)
    loaded = load_panel_from_parquet("price", layout=layout)
    panel, vhash = build_orchestrator_panel(loaded)
    assert panel is loaded.panel
    assert vhash == loaded.data_version_hash


def test_contract_accepts_data_version_hash(tmp_path):
    layout, _ = _ingest(tmp_path)
    loaded = load_panel_from_parquet("price", layout=layout)
    # data_version_hash 是新增契约键，必须被接受（不抛 UnknownContextFieldError）
    rc = ResearchContext.from_kwargs({
        "panel": loaded.panel,
        "data_version_hash": loaded.data_version_hash,
        "round_idx": 1,
        "batch_id": "b1",
    })
    d = rc.to_dict()
    assert d["data_version_hash"] == loaded.data_version_hash

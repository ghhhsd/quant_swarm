"""v5.7 真实数据接入：落盘布局 + 离线导入 + 主链路桥接测试。"""
import pytest

from quant_swarm.core.data import (
    DataLayout, IngestPipeline, ColumnMapping,
    TUSHARE_PRICE_MAPPING, DEFAULT_DATA_ROOT,
    generate_synthetic_data, ParquetArtifactStore, build_panel_artifact,
)
from quant_swarm.orchestration.contract import ResearchContext


def _ingest(tmp_path, n_days=150, n_assets=12, seed=7, *, event_log):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(n_days, n_assets, seed=seed)
    result = IngestPipeline(layout, event_log=event_log).ingest_dataframe(df, source_id="price")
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

def test_ingest_csv_and_load_parquet(tmp_event_log, tmp_path):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(120, 10, seed=1)
    rename = {
        "date": "trade_date", "asset": "ts_code", "close": "close",
        "volume": "vol", "turnover": "turnover",
        "pe_ratio": "pe_ttm", "market_cap": "total_mv",
    }
    csv_path = layout.raw_dir / "price.csv"
    df.rename(rename).write_csv(str(csv_path))

    pipeline = IngestPipeline(layout, event_log=tmp_event_log)
    result = pipeline.ingest_csv(str(csv_path), source_id="price")
    assert result.n_rows == df.height
    assert result.n_partitions > 0
    assert result.version_hash

    loaded = pipeline.load_parquet("price")
    assert loaded.height == df.height
    assert "returns" in loaded.columns  # 由 close 日环比自动计算


def test_ingest_computes_returns_from_close(tmp_event_log, tmp_path):
    layout = DataLayout(str(tmp_path)).ensure_dirs()
    df = generate_synthetic_data(120, 10, seed=2)
    # 去掉 returns 列，验证 ingest 用 close 日环比补 returns
    df = df.drop("returns")
    result = IngestPipeline(layout, event_log=tmp_event_log).ingest_dataframe(df, source_id="price")
    loaded = IngestPipeline(layout, event_log=tmp_event_log).load_parquet("price")
    assert "returns" in loaded.columns
    assert loaded["returns"].null_count() < loaded.height  # 首日 NaN 正常


# --- 生产侧产物 ---

def _artifact(layout, *, event_log, name="panel_price"):
    store = ParquetArtifactStore(layout, event_log=event_log)
    artifact = build_panel_artifact(store, name=name, base_source_id="price")
    return artifact, store.open(name, artifact.version)


def test_build_panel_artifact(tmp_event_log, tmp_path):
    layout, result = _ingest(tmp_path, event_log=tmp_event_log)
    artifact, panel = _artifact(layout, event_log=tmp_event_log)
    assert artifact.n_dates == 150
    assert artifact.n_assets == 12
    assert artifact.content_hash
    assert panel.shape() == (150, 12)
    assert panel.artifact_id == artifact.version


def test_open_requires_pinned_version(tmp_event_log, tmp_path):
    layout, _ = _ingest(tmp_path, event_log=tmp_event_log)
    artifact, panel = _artifact(layout, event_log=tmp_event_log)
    assert panel.provenance.value == "published"
    assert artifact.version


def test_contract_accepts_data_version_hash(tmp_event_log, tmp_path):
    layout, _ = _ingest(tmp_path, event_log=tmp_event_log)
    artifact, panel = _artifact(layout, event_log=tmp_event_log)
    # data_version_hash 是契约键，必须被接受（不抛 UnknownContextFieldError）
    rc = ResearchContext.from_kwargs({
        "panel": panel,
        "data_version_hash": artifact.content_hash,
        "round_idx": 1,
        "batch_id": "b1",
    })
    d = rc.to_dict()
    assert d["data_version_hash"] == artifact.content_hash


# --- v5.11: 字符串日期导入（FTShare 等 API 源返回 string 而非 Date）---

def test_coerce_string_date_iso_and_compact():
    """polars 2.x 移除了 String→Date 直接 cast；两种常见格式都要能转。"""
    import polars as pl
    from quant_swarm.core.data.source import _coerce_contract_dtypes
    from quant_swarm.core.data.contract import DEFAULT_DATA_CONTRACT as C

    df = pl.DataFrame({
        "date": ["2026-11-27", "20261128"],
        "asset": ["600519", "600519"],
        "close": ["10.0", "11.0"],
    })
    out = _coerce_contract_dtypes(df, C)
    assert out.schema["date"] == pl.Date
    assert str(out["date"][0]) == "2026-11-27"
    assert str(out["date"][1]) == "2026-11-28"


def test_coerce_invalid_string_date_becomes_null():
    """负向对照：非法日期必须安全置 null，不能抛异常污染整批导入。"""
    import polars as pl
    from quant_swarm.core.data.source import _coerce_contract_dtypes
    from quant_swarm.core.data.contract import DEFAULT_DATA_CONTRACT as C

    df = pl.DataFrame({
        "date": ["not-a-date", ""], "asset": ["x", "y"], "close": ["1.0", "2.0"],
    })
    out = _coerce_contract_dtypes(df, C)
    assert out["date"].null_count() == 2


def test_ingest_api_style_string_dates_end_to_end(tmp_path):
    """FTShare 风格（string 日期 + 字符串数值 + 专用映射）能完整落盘读回。"""
    import polars as pl
    from quant_swarm.core.event_log import SqliteEventLog

    layout = DataLayout(str(tmp_path)).ensure_dirs()
    raw = pl.DataFrame({
        "trade_date": ["2026-11-26", "2026-11-27"],
        "stock_code": ["600519", "600519"],
        "total_market_cap": ["1800413933509.8", "1840570146048.36"],
        "pe_ttm": ["19.99", "22.40"],
    })
    mapping = ColumnMapping({
        "trade_date": "date", "stock_code": "asset",
        "total_market_cap": "market_cap", "pe_ttm": "pe_ratio",
    })
    elog = SqliteEventLog(str(tmp_path / "events" / "probe.jsonl"))
    pipeline = IngestPipeline(layout, event_log=elog)
    result = pipeline.ingest_dataframe(
        raw, source_id="ft_val", mapping=mapping, batch_id="ft_val_probe",
    )
    assert result.n_rows == 2
    back = pipeline.load_parquet("ft_val")
    assert back.schema["date"] == pl.Date
    assert "asset" in back.columns
    assert back["market_cap"][0] == 1800413933509.8
    assert back["pe_ratio"][0] == 19.99

"""manifest 测试。"""
import datetime as dt
import pytest
import polars as pl
from quant_swarm.core.data import (
    ManifestBuilder, DataManifest, BatchCommitLog,
    compute_version_hash,
)
from quant_swarm.core.event_log import SqliteEventLog


def _make_df():
    return pl.DataFrame({
        "date": [dt.date(2018, 1, 1), dt.date(2018, 1, 2)],
        "asset": ["A001", "A002"],
        "returns": [0.01, 0.02],
        "close": [100.0, 101.0],
    })


def test_manifest_build(tmp_path):
    """manifest 构建。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    builder = ManifestBuilder(log)
    df = _make_df()
    manifest = builder.build(df, contract_hash="abc123",
                             partition_key="date")
    assert manifest.row_count == 2
    assert manifest.asset_count == 2
    assert manifest.partition_key == "date"
    assert manifest.content_hash()  # 非空


def test_manifest_hash_changes_with_schema(tmp_event_log, ):
    """schema 变化时 manifest 哈希变化。"""
    builder = ManifestBuilder(event_log=tmp_event_log)
    df1 = _make_df()
    m1 = builder.build(df1, "abc", partition_key="date")

    # 加一列（schema 变化）
    df2 = df1.with_columns(pl.lit(0.0).alias("new_field"))
    m2 = builder.build(df2, "abc", partition_key="date")

    assert m1.content_hash() != m2.content_hash()


def test_version_hash_includes_manifest(tmp_event_log, ):
    """版本哈希包含 manifest。"""
    builder = ManifestBuilder(event_log=tmp_event_log)
    df = _make_df()
    m = builder.build(df, "abc", partition_key="date")
    h1 = compute_version_hash(m, df)
    h2 = compute_version_hash(m, df)
    assert h1 == h2

    # schema 变化 → 版本哈希变化
    df2 = df.with_columns(pl.lit(0.0).alias("new_field"))
    m2 = builder.build(df2, "abc", partition_key="date")
    h3 = compute_version_hash(m2, df2)
    assert h1 != h3


def test_batch_commit_log(tmp_path):
    """提交日志写事件流。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    commit_log = BatchCommitLog(log)
    record = commit_log.commit(
        batch_id="batch_001",
        date_partitions=["2018-01-01", "2018-01-02"],
        row_counts={"2018-01-01": 100, "2018-01-02": 100},
        content_hash="abc",
        manifest_hash="def",
    )
    assert record.batch_id == "batch_001"

    # 从事件流读
    records = commit_log.get_committed_batches()
    assert len(records) == 1
    assert records[0].batch_id == "batch_001"


def test_batch_committed_check(tmp_path):
    """批次提交检查。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    commit_log = BatchCommitLog(log)
    commit_log.commit(
        batch_id="batch_001",
        date_partitions=["2018-01-01"],
        row_counts={"2018-01-01": 100},
        content_hash="abc",
        manifest_hash="def",
    )
    assert commit_log.is_batch_committed("batch_001")
    assert not commit_log.is_batch_committed("batch_002")
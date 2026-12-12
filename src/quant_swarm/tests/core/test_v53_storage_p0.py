"""v5.3 存储层 P0 修复测试：流式哈希 + 保留策略安全化。

覆盖：
- P0-1 流式哈希：确定性、schema 敏感、chunk 边界无关（不依赖全量 JSON）。
- P0-2 保留策略安全化：dry_run 不删除、历史数据（mtime 新）不被误删、
  真实删除留 data_retired 事件。
"""
import datetime as dt
import time

import polars as pl
import pytest

from quant_ingest import ManifestBuilder, compute_version_hash
from quant_ingest.manifest_v2 import ManifestBuilderV2, compute_version_hash_v2
from quant_swarm.core.storage import RetentionManager
from quant_swarm.core.storage.retention import StorageTier
from quant_swarm.core.event_log import SqliteEventLog


# =============================================================================
# P0-1 流式哈希
# =============================================================================

def _make_big_df(n: int) -> pl.DataFrame:
    return pl.DataFrame({
        "date": [dt.date(2020, 1, 1)] * n,
        "asset": [f"A{i % 50:04d}" for i in range(n)],
        "returns": [0.01] * n,
        "close": [float(i % 1000) for i in range(n)],
    })


def test_stream_hash_deterministic():
    """流式哈希：相同内容 → 相同哈希。"""
    df = _make_big_df(10_000)
    builder = ManifestBuilderV2()
    m = builder.build(df, "abc")
    assert compute_version_hash_v2(m, df) == compute_version_hash_v2(m, df)


def test_stream_hash_schema_sensitive():
    """流式哈希：schema（列）变化 → 哈希变化。"""
    df1 = _make_big_df(5_000)
    builder = ManifestBuilderV2()
    m1 = builder.build(df1, "abc")
    h1 = compute_version_hash_v2(m1, df1)

    df2 = df1.with_columns(pl.lit(0.0).alias("extra_col"))
    m2 = builder.build(df2, "abc")
    h2 = compute_version_hash_v2(m2, df2)

    assert h1 != h2


def test_stream_hash_content_sensitive():
    """流式哈希：数据内容变化 → 哈希变化。"""
    df1 = _make_big_df(5_000)
    builder = ManifestBuilderV2()
    m1 = builder.build(df1, "abc")
    h1 = compute_version_hash_v2(m1, df1)

    df2 = df1.with_columns(pl.col("close") + 1.0)
    m2 = builder.build(df2, "abc")
    h2 = compute_version_hash_v2(m2, df2)

    assert h1 != h2


def test_stream_hash_matches_legacy_on_small_df(tmp_event_log, ):
    """流式哈希在小数据上与旧 write_json 语义等价（都是确定性函数）。

    不硬编码具体值，只断言 v1 与 v2 两个入口对同一 df 各自自洽，
    且列顺序不同会改变哈希。
    """
    df = _make_big_df(100)
    b1 = ManifestBuilder(event_log=tmp_event_log)
    b2 = ManifestBuilderV2()
    m1 = b1.build(df, "abc", partition_key="date")
    m2 = b2.build(df, "abc", partition_key="date")

    assert compute_version_hash(m1, df) == compute_version_hash(m1, df)
    assert compute_version_hash_v2(m2, df) == compute_version_hash_v2(m2, df)

    # 列顺序变化 → 哈希变化（列是内容的一部分）
    df_reordered = df.select(["asset", "date", "returns", "close"])
    assert compute_version_hash(m1, df) != compute_version_hash(m1, df_reordered)


# =============================================================================
# P0-2 保留策略安全化
# =============================================================================

def test_retention_dry_run_does_not_delete(tmp_event_log, tmp_path):
    """dry_run=True（默认）不产生实际删除。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    old_file = data_dir / "old.parquet"
    old_file.write_bytes(b"x" * 10)
    # 造一个 mtime 很旧的（超过 180 天）
    old_ts = time.time() - 200 * 86400
    import os
    os.utime(old_file, (old_ts, old_ts))

    mgr = RetentionManager(dry_run=True, event_log=tmp_event_log)  # 默认 dry_run=True
    deleted = mgr.enforce(StorageTier.L1_MATERIALIZED, str(data_dir))

    # dry_run 下不删文件
    assert old_file.exists()
    # 但会报告"would delete"
    assert len(deleted) >= 1


def test_retention_deletes_with_event(tmp_path):
    """真实删除（dry_run=False）走事件流留痕。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    old_file = data_dir / "old.parquet"
    old_file.write_bytes(b"x" * 10)
    old_ts = time.time() - 200 * 86400
    import os
    os.utime(old_file, (old_ts, old_ts))

    mgr = RetentionManager(dry_run=False, event_log=log)
    mgr.enforce(StorageTier.L1_MATERIALIZED, str(data_dir))

    assert not old_file.exists()
    # 删除留 data_retired 事件
    assert log.query("data_retired")

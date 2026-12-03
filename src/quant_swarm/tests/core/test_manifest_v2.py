"""Manifest v2 测试。"""
import datetime as dt
import pytest
import polars as pl
from quant_swarm.core.storage import (
    ManifestBuilderV2, RuntimeFingerprint, capture_runtime_fingerprint,
    compute_version_hash_v2,
)


def _make_df():
    return pl.DataFrame({
        "date": [dt.date(2018, 1, 1)],
        "asset": ["A001"],
        "returns": [0.01],
    })


def test_runtime_fingerprint():
    """运行时指纹。"""
    fp = capture_runtime_fingerprint()
    assert fp.python_version
    assert fp.polars_version
    assert fp.numpy_version
    assert fp.content_hash()


def test_manifest_hash_includes_runtime():
    """manifest 哈希含 runtime_fingerprint。"""
    fp1 = RuntimeFingerprint("3.10", "0.20", "1.24", "1.10", "linux")
    fp2 = RuntimeFingerprint("3.11", "0.20", "1.24", "1.10", "linux")

    builder1 = ManifestBuilderV2(fingerprint=fp1)
    builder2 = ManifestBuilderV2(fingerprint=fp2)
    df = _make_df()

    m1 = builder1.build(df, "abc")
    m2 = builder2.build(df, "abc")

    assert m1.content_hash() != m2.content_hash()


def test_version_hash_v2():
    """版本哈希。"""
    builder = ManifestBuilderV2()
    df = _make_df()
    m = builder.build(df, "abc")
    h1 = compute_version_hash_v2(m, df)
    h2 = compute_version_hash_v2(m, df)
    assert h1 == h2

    # schema 变化 → 哈希变化
    df2 = df.with_columns(pl.lit(0.0).alias("new_field"))
    m2 = builder.build(df2, "abc")
    h3 = compute_version_hash_v2(m2, df2)
    assert h1 != h3
"""两阶段提交测试。"""
import datetime as dt
import pytest
import polars as pl
from pathlib import Path
from quant_ingest.atomic_replace import TwoPhaseCommitter


def _make_df():
    return pl.DataFrame({
        "date": [dt.date(2018, 1, 1), dt.date(2018, 1, 2)],
        "asset": ["A001", "A002"],
        "returns": [0.01, 0.02],
    })


def test_commit_success(tmp_event_log, tmp_path):
    """提交成功。"""
    committer = TwoPhaseCommitter(target_dir=str(tmp_path / "data"),
                      event_log=tmp_event_log)
    df = _make_df()
    partitions = df.partition_by("date", as_dict=True)

    with committer.stage("batch_001") as staging:
        for key, part_df in partitions.items():
            date_val = key[0] if isinstance(key, tuple) else key
            staging.write_partition(f"date={date_val}", part_df)
        staging.set_manifest_hash("abc123")

    # 分区文件存在
    assert (tmp_path / "data" / "date=2018-01-01" / "data.parquet").exists()
    assert (tmp_path / "data" / "date=2018-01-02" / "data.parquet").exists()

    # 提交标记存在
    assert (tmp_path / "data" / "date=2018-01-01" / "_SUCCESS").exists()

    # staging 被清理
    assert len(list((tmp_path / "data" / ".staging").iterdir())) == 0


def test_commit_rollback(tmp_event_log, tmp_path):
    """异常时回滚。"""
    committer = TwoPhaseCommitter(target_dir=str(tmp_path / "data"),
                      event_log=tmp_event_log)
    df = _make_df()

    with pytest.raises(RuntimeError):
        with committer.stage("batch_001") as staging:
            staging.write_partition("date=2018-01-01", df)
            raise RuntimeError("模拟崩溃")

    # 正式目录为空
    assert not (tmp_path / "data" / "date=2018-01-01").exists()


def test_partition_exists_only_if_committed(tmp_event_log, tmp_path):
    """判定分区存在的唯一标准是提交标记。"""
    committer = TwoPhaseCommitter(target_dir=str(tmp_path / "data"),
                      event_log=tmp_event_log)
    # 手动创建一个没有 _SUCCESS 的分区
    partition_dir = tmp_path / "data" / "date=2018-01-01"
    partition_dir.mkdir(parents=True)
    (partition_dir / "data.parquet").write_bytes(b"fake")

    assert not committer.is_partition_committed("date=2018-01-01")


def test_commit_marker_loaded(tmp_event_log, tmp_path):
    """提交标记可加载。"""
    committer = TwoPhaseCommitter(target_dir=str(tmp_path / "data"),
                      event_log=tmp_event_log)
    df = _make_df()
    with committer.stage("batch_001") as staging:
        staging.write_partition("date=2018-01-01",
                                df.filter(pl.col("date") == dt.date(2018, 1, 1)))
        staging.set_manifest_hash("abc123")

    marker = committer.load_commit_marker("date=2018-01-01")
    assert marker is not None
    assert marker.manifest_hash == "abc123"
    assert len(marker.files) == 1
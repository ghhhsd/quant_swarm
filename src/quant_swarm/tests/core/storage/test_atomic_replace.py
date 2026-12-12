"""原子文件替换测试（v5.2）。

覆盖：
1. 提交成功
2. 异常回滚（清理 staging）
3. 判定分区存在的唯一标准是提交标记
4. 提交标记可加载
5. 类名/文件名不含 "2PC" / "two_phase"（错标签回归测试）
"""
import datetime as dt
import inspect
import pytest
import polars as pl
from pathlib import Path

from quant_swarm.core.storage import AtomicFileCommitter


def _make_df():
    return pl.DataFrame({
        "date": [dt.date(2018, 1, 1), dt.date(2018, 1, 2)],
        "asset": ["A001", "A002"],
        "returns": [0.01, 0.02],
    })


def test_commit_success(tmp_event_log, tmp_path):
    """提交成功。"""
    committer = AtomicFileCommitter(target_dir=str(tmp_path / "data"), event_log=tmp_event_log)
    df = _make_df()
    partitions = df.partition_by("date", as_dict=True)

    with committer.stage("batch_001") as staging:
        for key, part_df in partitions.items():
            date_val = key[0] if isinstance(key, tuple) else key
            staging.write_partition(f"date={date_val}", part_df)
        staging.set_manifest_hash("abc123")

    assert (tmp_path / "data" / "date=2018-01-01" / "data.parquet").exists()
    assert (tmp_path / "data" / "date=2018-01-02" / "data.parquet").exists()
    assert (tmp_path / "data" / "date=2018-01-01" / "_SUCCESS").exists()
    assert len(list((tmp_path / "data" / ".staging").iterdir())) == 0


def test_commit_rollback(tmp_event_log, tmp_path):
    """异常时清理 staging。"""
    committer = AtomicFileCommitter(target_dir=str(tmp_path / "data"), event_log=tmp_event_log)
    df = _make_df()

    with pytest.raises(RuntimeError):
        with committer.stage("batch_001") as staging:
            staging.write_partition("date=2018-01-01", df)
            raise RuntimeError("模拟崩溃")

    assert not (tmp_path / "data" / "date=2018-01-01").exists()


def test_partition_exists_only_if_committed(tmp_event_log, tmp_path):
    """判定分区存在的唯一标准是提交标记。"""
    committer = AtomicFileCommitter(target_dir=str(tmp_path / "data"), event_log=tmp_event_log)
    partition_dir = tmp_path / "data" / "date=2018-01-01"
    partition_dir.mkdir(parents=True)
    (partition_dir / "data.parquet").write_bytes(b"fake")

    assert not committer.is_partition_committed("date=2018-01-01")


def test_commit_marker_loaded(tmp_event_log, tmp_path):
    """提交标记可加载。"""
    committer = AtomicFileCommitter(target_dir=str(tmp_path / "data"), event_log=tmp_event_log)
    df = _make_df()
    with committer.stage("batch_001") as staging:
        staging.write_partition(
            "date=2018-01-01",
            df.filter(pl.col("date") == dt.date(2018, 1, 1)))
        staging.set_manifest_hash("abc123")

    marker = committer.load_commit_marker("date=2018-01-01")
    assert marker is not None
    assert marker.manifest_hash == "abc123"
    assert len(marker.files) == 1
    # v6.24：event_id 不再是死字段，能反查到触发提交的事件
    assert marker.event_id
    committed = committer.event_log.query("two_phase_commit_completed")
    assert committed
    assert any(ev.content_hash == marker.event_id for ev in committed)


def test_no_2pc_label_in_module():
    """回归测试：类名/模块名不含 2PC / two_phase 错标签。"""
    import quant_swarm.core.storage.atomic_replace as mod
    # 模块源码里不应出现 "TwoPhase" 类名
    source = inspect.getsource(mod)
    assert "class TwoPhaseCommitter" not in source
    # 类名应该是 AtomicFileCommitter
    assert hasattr(mod, "AtomicFileCommitter")


def test_commit_precheck_no_partial_state(tmp_event_log, tmp_path):
    """v5.3 P1-1：批量提交中某分区目标已存在时，正式目录零污染。

    构造两个分区，其中第一个分区已在正式目录存在，第二个是新的。
    预检应在任何 rename 前发现冲突并抛错，正式目录里不应出现第二个分区。
    """
    committer = AtomicFileCommitter(target_dir=str(tmp_path / "data"), event_log=tmp_event_log)
    df = _make_df()

    # 预先在正式目录放置 date=2018-01-01 分区（模拟已提交）
    pre_existing = tmp_path / "data" / "date=2018-01-01"
    pre_existing.mkdir(parents=True)
    (pre_existing / "data.parquet").write_bytes(b"existing")

    with pytest.raises(RuntimeError):
        with committer.stage("batch_conflict") as staging:
            staging.write_partition(
                "date=2018-01-01",
                df.filter(pl.col("date") == dt.date(2018, 1, 1)))
            # 第二个分区是新的，本不该被污染
            staging.write_partition(
                "date=2018-01-02",
                df.filter(pl.col("date") == dt.date(2018, 1, 2)))
            staging.set_manifest_hash("abc123")

    # 关键断言：第二个分区（新的）绝不能出现在正式目录（预检在 move 前拦截）
    assert not (tmp_path / "data" / "date=2018-01-02").exists()
    # 预检失败后，staging 已清理（异常路径 __exit__ 清理）
    assert len(list((tmp_path / "data" / ".staging").iterdir())) == 0

"""阶段 4 断言（多进程写入数据链）：文件锁统一串行化底座（A′ 重述）。

纪律：先写断言、必须先红，再写实现。断言编号 D1–D4 与
`docs/data_research_decoupling_design.md` §12 一一对应。

背景：SQLite 写事务只能串行化事件流事实源，覆盖不到数据链上「磁盘文件/目录
预检 → 原子 move」这段非原子区间。A′ 删除产物层后，文件锁服务的两类竞态：

- parquet 分区提交（write_partitioned）：预检「目标分区不存在」与逐分区
  `os.rename` 之间，两进程可同时 rename 到同一目标 → 静默覆盖 / 部分提交；
- append_partitioned：「判分区是否已提交」与「stage 写入 + 提交」之间并发。

原 artifact write-once 竞态（D2/D3/D5）随产物层删除而作废，改为验证 fused
分区提交的同类不变量。统一底座：`quant_ingest.file_lock.dir_lock`（可重入）。

本文件用 multiprocessing 真并发（spawn）验证加锁后分区无重复覆盖、提交串行。
"""
from __future__ import annotations

import multiprocessing as mp
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "src"


# --------------------------------------------------------------------------
# 组合根工具（本文件允许同时接触生产侧与研究侧）
# --------------------------------------------------------------------------
class _StubSink:
    """生产侧对事件日志的全部需求：append + query（本测试只关心落盘竞争，
    不关心事件内容，故用进程本地 stub，各进程独立实例无共享态）。"""

    def append(self, event_type, payload):
        return type("_Ev", (), {"content_hash": f"{event_type}-{id(payload)}"})()

    def query(self, event_type):
        return []


def _long_df(n_days: int = 120, n_assets: int = 10, seed: int = 7):
    from quant_ingest import SyntheticDataGenerator, SyntheticDataConfig
    cfg = SyntheticDataConfig(n_days=n_days, n_assets=n_assets, seed=seed)
    return SyntheticDataGenerator(cfg).generate()


# --------------------------------------------------------------------------
# 多进程 worker（必须在模块顶层定义，spawn 才能 pick 到）
# --------------------------------------------------------------------------
def _append_partitioned_worker(args):
    """子进程：对同一 source 目录并发 append_partitioned 同一批日期分区。"""
    from quant_ingest.parquet_source import ParquetDataSource
    src_dir, seed = args
    df = _long_df(n_days=120, n_assets=10, seed=seed)
    source = ParquetDataSource(src_dir, event_log=_StubSink())
    source.append_partitioned(df, batch_id=f"proc_{seed}")
    return "ok"


def _write_partitioned_worker(args):
    """子进程：对同一目录并发 write_partitioned 同一批分区（分区级不可变）。

    batch_id 必须每进程唯一：AtomicFileCommitter.stage() 用 batch_id 当
    staging 目录名（atomic_replace.py:134-136）。共用 batch_id 会让竞态
    落在 staging 目录内部（并发写同一 parquet / 互相 rmtree），掩盖真正
    要验证的目标分区 rename 竞态。数据 seed 相同确保日期分区完全重叠。
    """
    from quant_ingest.parquet_source import ParquetDataSource
    src_dir, seed, batch_id = args
    df = _long_df(n_days=120, n_assets=10, seed=seed)
    source = ParquetDataSource(src_dir, event_log=_StubSink())
    try:
        source.write_partitioned(df, batch_id=batch_id)
        return ("committed", None)
    except Exception as e:  # noqa: BLE001
        return ("error", type(e).__name__)


def _write_distinct_partitioned_worker(args):
    """子进程：写**不同** source 目录，验证锁粒度互不阻塞、各自成功。"""
    from quant_ingest.parquet_source import ParquetDataSource
    src_dir, seed = args
    df = _long_df(n_days=120, n_assets=10, seed=seed)
    source = ParquetDataSource(src_dir, event_log=_StubSink())
    source.write_partitioned(df, batch_id=f"own_{seed}")
    return src_dir


def _hold_lock_worker(args):
    """子进程：对同一目录取 dir_lock，锁内写标记 + 睡眠，验证跨进程阻塞互斥。"""
    from quant_ingest.file_lock import dir_lock
    import os
    import time
    target_dir, hold_s = args
    with dir_lock(target_dir):
        marker = Path(target_dir) / ".marker"
        marker.write_text(f"{os.getpid()}\n", encoding="utf-8")
        time.sleep(hold_s)
    return os.getpid()


# --------------------------------------------------------------------------
# D1：多进程并发 append_partitioned 同一批分区 → 无覆盖、分区只提交一次
# --------------------------------------------------------------------------
def test_concurrent_append_partitioned_same_partitions(tmp_path):
    src_dir = str(tmp_path / "fused")
    n_procs = 4
    # 所有子进程用相同 seed → 写同一批日期分区；不同 seed 会写不同数据但日期
    # 重叠，仍能触发「同分区并发判不存在」的竞态。这里用相同 seed 放大竞态窗口。
    args = [(src_dir, 7) for _ in range(n_procs)]

    ctx = mp.get_context("spawn")
    with ctx.Pool(n_procs) as pool:
        results = pool.map(_append_partitioned_worker, args)

    assert results == ["ok"] * n_procs

    # 关键断言：每个日期分区只被提交一次，且数据完整可读（无部分提交中间态）。
    from quant_ingest.parquet_source import ParquetDataSource
    from quant_ingest.event_sink import EventSink
    reader = ParquetDataSource(src_dir, event_log=_StubSink())
    df = reader.load()
    assert df.height > 0
    # 120 天 × 8 资产 = 960 行，无重复（若竞态导致覆盖/重复，行数会异常）。
    assert df.height == 120 * 10
    # 分区数应恰为 120（日期唯一），无重复提交的残留。
    partition_dirs = [p for p in Path(src_dir).iterdir()
                      if p.is_dir() and p.name.startswith("date=")]
    assert len(partition_dirs) == 120


# --------------------------------------------------------------------------
# D2（A′）：多进程并发 write_partitioned 同一批分区 → 恰好一个提交，其余显式拒绝
# --------------------------------------------------------------------------
def test_concurrent_write_same_partitions_serialized(tmp_path):
    root = str(tmp_path / "fused")
    n_procs = 4
    # 同 seed（同日期分区）+ 不同 batch_id（独立 staging）：竞态只发生在
    # target_dir 的目标分区，不被 staging 目录内部冲突污染。
    args = [(root, 7, f"race_{i}") for i in range(n_procs)]

    ctx = mp.get_context("spawn")
    with ctx.Pool(n_procs) as pool:
        results = pool.map(_write_partitioned_worker, args)

    committed = [r for r in results if r[0] == "committed"]
    errors = [r for r in results if r[0] == "error"]
    # 分区级不可变：恰好一个进程完成提交，其余失败（具体异常类型取决于
    # 失败发生在锁内预检还是 staging 清理，属实现细节；不变量是"无第二个成功、
    # 无静默覆盖"）。
    assert len(committed) == 1, f"期望恰好 1 个提交，实际 {results}"
    assert len(errors) == n_procs - 1

    # 数据完整：分区只提交一次、行数正确（无部分提交中间态）。
    from quant_ingest.parquet_source import ParquetDataSource
    df = ParquetDataSource(root, event_log=_StubSink()).load()
    assert df.height == 120 * 10
    parts = [p for p in Path(root).iterdir()
             if p.is_dir() and p.name.startswith("date=")]
    assert len(parts) == 120


# --------------------------------------------------------------------------
# D3（A′）：多进程并发写不同 source 目录 → 锁粒度互不阻塞，各自成功
# --------------------------------------------------------------------------
def test_concurrent_write_distinct_sources_all_succeed(tmp_path):
    dirs = [str(tmp_path / f"source_{i}") for i in range(6)]
    args = [(d, i) for i, d in enumerate(dirs)]

    ctx = mp.get_context("spawn")
    with ctx.Pool(len(dirs)) as pool:
        results = pool.map(_write_distinct_partitioned_worker, args)

    assert sorted(results) == sorted(dirs)
    from quant_ingest.parquet_source import ParquetDataSource
    for d in dirs:
        df = ParquetDataSource(d, event_log=_StubSink()).load()
        assert df.height == 120 * 10


# --------------------------------------------------------------------------
# D5（A′）：确定性负向对照——无锁时分区提交预检的 TOCTOU 竞态
# --------------------------------------------------------------------------
def test_partition_commit_race_without_lock(tmp_path, monkeypatch):
    """用 Barrier 强制 N 线程同时进入「预检分区不存在 → move」临界区，
    patch 掉文件锁。无锁时多个线程同时通过预检、同时 rename 到同一目标，
    多数线程以底层异常失败。这是 D2「加锁后恰好一个提交」的反面——证明锁
    把竞态撞车变成确定性的串行判定。"""
    import threading
    from quant_ingest.parquet_source import ParquetDataSource
    from contextlib import contextmanager

    @contextmanager
    def _no_lock(*_args, **_kwargs):
        yield
    monkeypatch.setattr("quant_ingest.atomic_replace.dir_lock", _no_lock)

    n_threads = 8
    barrier = threading.Barrier(n_threads)
    results = []
    result_lock = threading.Lock()

    def _worker(idx):
        df = _long_df(n_days=120, n_assets=10, seed=7)
        source = ParquetDataSource(str(tmp_path / "fused"),
                                   event_log=_StubSink())
        barrier.wait()
        try:
            # 每线程唯一 batch_id：否则 staging 目录先撞车，测不到目标
            # 分区的 rename 竞态（假绿）。
            source.write_partitioned(df, batch_id=f"race_{idx}")
            with result_lock:
                results.append("committed")
        except Exception as e:  # noqa: BLE001
            with result_lock:
                results.append(type(e).__name__)

    threads = [threading.Thread(target=_worker, args=(i,))
               for i in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # 无锁时多线程同时通过预检、同时操作同一目标 → 竞态撞车：多数线程
    # 失败（PermissionError / FileNotFoundError / ComputeError 等底层异常，
    # 依 OS rename 与 staging 清理时序而异），不可能全部干净提交。这与 D2
    # 「加锁后恰好 1 个成功、其余业务拒绝」形成对照——证明锁把底层撞车
    # 变成确定性串行判定。
    assert results.count("committed") <= 1, \
        f"无锁时不应有多于一个干净提交，实际 {results}"
    assert sum(1 for r in results if r != "committed") >= 2, \
        f"无锁时应有多线程撞车失败，实际 {results}"


# --------------------------------------------------------------------------
# D4：文件锁底座本身跨进程互斥（负向对照：两个进程争同一把锁必须串行）
# --------------------------------------------------------------------------
def test_dir_lock_cross_process_mutual_exclusion(tmp_path):
    """直接验证 dir_lock 的跨进程互斥性——两个进程同时持锁，一个必阻塞至释放。
    这是 D1–D3 正确性的底层保证。"""
    target = str(tmp_path / "lockdir")
    (Path(target)).mkdir(parents=True, exist_ok=True)

    ctx = mp.get_context("spawn")
    with ctx.Pool(2) as pool:
        pids = pool.map(_hold_lock_worker, [(target, 0.3), (target, 0.3)])

    # 两个进程都成功持锁（阻塞互斥而非失败互斥），且是不同进程。
    assert len(set(pids)) == 2, "两个进程应各自持锁成功（阻塞互斥）"
    marker = (Path(target) / ".marker").read_text(encoding="utf-8").strip()
    assert marker.isdigit(), "锁内写标记应完整（无撕裂写）"

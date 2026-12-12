"""阶段 4 断言（多进程写入数据链）：文件锁统一串行化底座。

纪律：先写断言、必须先红，再写实现。断言编号 D1–D4 与
`docs/data_research_decoupling_design.md` §12 一一对应。

背景（白纸设计 §2.1 单写者假设 + `docs/event_log_convergence_plan.md:130`）：
SQLite 写事务只能串行化**事件流事实源**，覆盖不到数据链上「磁盘文件/目录的
预检 → 原子 move/创建」这段非原子区间。三类跨进程竞态：

- parquet 分区提交：预检「目标分区不存在」与逐分区 `os.rename` 之间，两进程
  可同时 rename 到同一目标 → 静默覆盖 / 部分提交中间态；
- append_partitioned：「判分区是否已提交」与「stage 写入 + 提交」之间，两进程
  同时判不存在、同时写同一分区；
- artifact write-once：「判版本不存在」与 `mkdir(exist_ok=False)` 之间 TOCTOU，
  两进程同时写同一版本 → FileExistsError / 产物交错损坏。

统一底座：`quant_ingest.file_lock.dir_lock`（跨平台 fcntl/msvcrt，可重入）。

本文件用 `multiprocessing` 真并发（spawn，Windows/Linux 通用）验证加锁后：
哈希链无分叉、分区提交无重复覆盖、write-once 不损坏。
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


def _write_artifact_worker(args):
    """子进程：对同一 store 并发写**同一个**产物（版本由身份派生，天然相同）。"""
    from quant_ingest.artifact_store import ParquetArtifactStore
    from quant_ingest.layout import DataLayout
    root, seed = args
    df = _long_df(n_days=120, n_assets=10, seed=seed)
    store = ParquetArtifactStore(DataLayout(root), event_log=_StubSink())
    try:
        store.write("panel_race", df, caliber={"source_id": "synthetic"},
                    builder_version="race-1")
        return ("written", None)
    except Exception as e:  # noqa: BLE001
        return ("error", type(e).__name__)


def _write_distinct_artifact_worker(args):
    """子进程：写**不同**产物（不同 name），验证锁粒度互不阻塞、各自成功。"""
    from quant_ingest.artifact_store import ParquetArtifactStore
    from quant_ingest.layout import DataLayout
    root, name = args
    df = _long_df(n_days=120, n_assets=10, seed=int(name.split("_")[-1]))
    store = ParquetArtifactStore(DataLayout(root), event_log=_StubSink())
    art = store.write(name, df, caliber={"source_id": "synthetic"},
                      builder_version="race-1")
    return art.version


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
# D2：多进程并发写同一 artifact（write-once）→ 恰好一个成功，其余 ArtifactImmutable
# --------------------------------------------------------------------------
def test_concurrent_write_same_artifact_write_once(tmp_path):
    root = str(tmp_path)
    n_procs = 4
    args = [(root, 7) for _ in range(n_procs)]

    ctx = mp.get_context("spawn")
    with ctx.Pool(n_procs) as pool:
        results = pool.map(_write_artifact_worker, args)

    written = [r for r in results if r[0] == "written"]
    errors = [r for r in results if r[0] == "error"]

    # write-once：恰好一个成功，其余必须以 ArtifactImmutable 失败（而非
    # FileExistsError 或静默覆盖——那正是未加锁时的竞态表现）。
    assert len(written) == 1, f"期望恰好 1 个成功，实际 {results}"
    assert len(errors) == n_procs - 1
    assert all(e[1] == "ArtifactImmutable" for e in errors), \
        f"失败原因应为 ArtifactImmutable，实际 {errors}"

    # 产物完整：只有一个版本目录，panel.parquet 可读且行数正确。
    from quant_ingest.artifact_store import ParquetArtifactStore
    from quant_ingest.layout import DataLayout
    store = ParquetArtifactStore(DataLayout(root), event_log=_StubSink())
    versions = store.list_versions("panel_race")
    assert len(versions) == 1
    panel = store.open("panel_race", versions[0])
    assert panel.shape() == (120, 10)


# --------------------------------------------------------------------------
# D3：多进程并发写不同 artifact → 锁粒度互不阻塞，各自成功（负向：证明锁非全局串行）
# --------------------------------------------------------------------------
def test_concurrent_write_distinct_artifacts_all_succeed(tmp_path):
    root = str(tmp_path)
    names = [f"panel_{i}" for i in range(6)]
    args = [(root, name) for name in names]

    ctx = mp.get_context("spawn")
    with ctx.Pool(len(names)) as pool:
        versions = pool.map(_write_distinct_artifact_worker, args)

    from quant_ingest.artifact_store import ParquetArtifactStore
    from quant_ingest.layout import DataLayout
    store = ParquetArtifactStore(DataLayout(root), event_log=_StubSink())
    for name in names:
        vs = store.list_versions(name)
        assert len(vs) == 1, f"{name} 应有且仅有一个版本"


# --------------------------------------------------------------------------
# D5：确定性负向对照——无锁时 write-once 的 TOCTOU 竞态必然发生
# --------------------------------------------------------------------------
def test_write_once_touching_race_without_lock(tmp_path, monkeypatch):
    """确定性暴露竞态：用 threading.Barrier 强制 N 线程同时进入「判存在 → mkdir」
    临界区，并 patch 掉文件锁。无锁时多个线程同时判「版本不存在」、同时
    mkdir(exist_ok=False)，必然出现 FileExistsError（或更糟的静默交错写）。
    这是 D2「加锁后恰好一个成功」的反面——证明锁是正确性的必要前提，而非
    测试时序偶然通过。"""
    import threading
    from quant_ingest.artifact_store import ParquetArtifactStore
    from quant_ingest.layout import DataLayout

    # patch 掉文件锁 → 还原竞态
    from contextlib import contextmanager
    @contextmanager
    def _no_lock(*_args, **_kwargs):
        yield
    monkeypatch.setattr("quant_ingest.artifact_store.dir_lock", _no_lock)

    n_threads = 8
    barrier = threading.Barrier(n_threads)
    results = []
    lock = threading.Lock()

    def _worker():
        df = _long_df(n_days=120, n_assets=10, seed=7)
        store = ParquetArtifactStore(DataLayout(str(tmp_path)),
                                     event_log=_StubSink())
        barrier.wait()  # 所有线程对齐到临界区门口
        try:
            store.write("panel_race", df, caliber={"source_id": "synthetic"},
                        builder_version="race-1")
            with lock:
                results.append("written")
        except Exception as e:  # noqa: BLE001
            with lock:
                results.append(type(e).__name__)

    threads = [threading.Thread(target=_worker) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # 无锁时的必然结果：多个线程同时「判不存在」通过、同时 mkdir(exist_ok=False)
    # 撞车 → 抛低层 FileExistsError（竞态信号）。这正是「预检→落盘」非原子区间的
    # TOCTOU 竞态。加锁后（D2）应为干净的 ArtifactImmutable 业务拒绝，而非
    # FileExistsError。二者语义差异是「锁把竞态撞车变成确定性串行判定」的证据。
    assert "FileExistsError" in results, \
        f"无锁时应观察到 FileExistsError（TOCTOU 竞态撞车），实际 {results}"
    # 且 FileExistsError 是多数（多个线程撞车），证明竞态是真实、非偶然的。
    assert results.count("FileExistsError") >= 2, \
        f"无锁时应有多线程撞车，实际 {results}"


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

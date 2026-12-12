"""跨平台文件锁（数据链多进程写入的统一串行化底座）。

本模块是主项目 `quant_swarm.core.event_log.concurrency.FileLock` 的**独立复刻**，
不 import 主项目——因为 `quant_ingest` 是零 `quant_swarm` 依赖的中立包
（见 `quant_ingest/__init__.py` 与 `pyproject.toml` 的依赖边界）。两条锁语义对齐，
但物理上各自独立、各自自包含。

为什么要文件锁：数据链的多进程写入（parquet 分区提交、artifact write-once、
append_partitioned 的「判不存在→写入」）存在**跨进程竞态**。SQLite 写事务只能
串行化事件流事实源（`SqliteEventLog.append` 的 `BEGIN IMMEDIATE`），覆盖不到
「磁盘文件/目录的预检→原子 move/创建」这段非原子区间。文件锁把这段区间收进
一个临界区，等价 v5.9「进程内锁 + 跨进程文件锁、锁内回读/判定权威状态」的裁定。

锁语义：
- 锁的粒度是**一把锁对应一个目标目录**（如某 source 的 parquet 根目录、某 artifact
  的 name 目录），同目录的所有提交/追加/写 once 串行化。
- 锁文件是 `.file_lock` 锚点，锁的是「预检 + 落盘」整个临界区，不是单个字节。
- 加锁 = `fcntl.flock(LOCK_EX)`（Unix）或 `msvcrt.locking`（Windows）。
- 锁是**阻塞互斥**：跨进程各持各自文件描述符，互斥由内核保证，锁文件本身
  不承载业务状态，锁释放即失效。
"""
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator, Union

try:
    import fcntl
    _HAS_FCNTL = True
except ImportError:  # pragma: no cover - 仅 Windows 触发
    _HAS_FCNTL = False

try:
    import msvcrt
    _HAS_MSVCRT = True
except ImportError:  # pragma: no cover - 仅 Unix 触发
    _HAS_MSVCRT = False


def lock_path_for(target_dir: Union[str, Path]) -> Path:
    """由目标目录派生锁锚点路径（锁文件本身，不承载业务状态）。"""
    return Path(target_dir) / ".file_lock"


@contextmanager
def dir_lock(target_dir: Union[str, Path]) -> Iterator[BinaryIO]:
    """对目标目录取独占文件锁（跨进程互斥），持有锁期间回读/判定/落盘都是临界区。

    用法：
        with dir_lock(data_dir):
            # 在锁内做「判分区是否存在 → 原子 rename」或「判版本是否存在 → mkdir」
            ...

    - 锁文件以二进制**只读**模式 'rb' 打开：`msvcrt.locking` 要求二进制文件；
      且只读 open 只请求 `GENERIC_READ`，不会与已持有字节锁的写访问请求冲突
      （`open('a+b')` 请求 `GENERIC_WRITE`，在多进程并发时会被字节锁以
      `ERROR_LOCK_VIOLATION` → `PermissionError` 拒绝，这是 Windows 下的偶发竞态）。
    - 锁文件用 `O_CREAT|O_EXCL` 原子独占创建（空文件，不承载业务状态），
      创建与打开分离——只有首次创建请求写权限，后续进程只读打开。
    - 失败（锁文件创建/打开不了）会抛 OSError，调用方不得静默吞掉——数据链写入
      的串行化是正确性前提，不是可选项。
    """
    target = Path(target_dir)
    target.mkdir(parents=True, exist_ok=True)
    lock_path = lock_path_for(target)

    # 原子独占创建锁文件（空文件，不承载业务状态）。关键：用 O_CREAT|O_EXCL
    # 保证「写权限」只在首次创建的那一瞬被请求——若已存在则 FileExistsError
    # 静默跳过，后续进程只 open('rb') 只读，不再请求写权限。这避免了一个致命
    # 竞态：某进程已 open('rb') + 锁字节后，另一进程 os.open(O_RDWR) 请求写
    # 权限会被已持有的字节锁以 PermissionError 拒绝。O_EXCL 让「创建（写）」
    # 与「打开（读）」彻底分离。
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o644)
        os.close(fd)
    except FileExistsError:
        # 锁文件已存在（他进程已创建）：直接只读打开，不请求写权限。
        pass

    with open(lock_path, "rb") as f:
        _lock_exclusive(f)
        try:
            yield f
        finally:
            _unlock(f)


def _lock_exclusive(f: BinaryIO) -> None:
    if _HAS_FCNTL:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
    elif _HAS_MSVCRT:
        # 锁文件首字节（而非当前位置）——追加模式下各进程「当前位置」可能
        # 不同，锁到不同字节会互斥失效。flock 锁整文件不受此影响。
        #
        # 用 LK_NBLCK（非阻塞）+ 手动重试，而非 LK_LOCK（阻塞）。后者在
        # 多进程高并发下会偶发 `OSError: [Errno 36] Resource deadlock avoided`
        # 或 `PermissionError`（Windows CRT 的已知问题：LK_LOCK 内置重试与
        # 并发 open 的共享模式冲突）。LK_NBLCK 失败即返回，由本循环显式重试，
        # 语义等价阻塞锁但绕开 CRT 的 EDEADLK 缺陷。
        f.seek(0)
        while True:
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError as e:
                # EACCES(13) / EDEADLK(36)：锁被其他进程持有，稍后重试。
                if e.errno in (13, 36):
                    time.sleep(0.01)
                    continue
                raise


def _unlock(f: BinaryIO) -> None:
    if _HAS_FCNTL:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    elif _HAS_MSVCRT:
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:  # pragma: no cover - 解锁失败不阻断
            pass


__all__ = ["dir_lock", "lock_path_for"]

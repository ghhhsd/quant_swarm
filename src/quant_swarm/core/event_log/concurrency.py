"""
并发安全（v3.1：多进程/多线程保护）。

关键设计：
1. 内存锁：threading.Lock。
2. 文件锁：fcntl.flock（Unix）/ msvcrt.locking（Windows）。
3. 跨平台。
"""
import os
from contextlib import contextmanager
import threading

try:
    import fcntl
    HAS_FCNTL = True
except ImportError:
    HAS_FCNTL = False

try:
    import msvcrt
    HAS_MSVCRT = True
except ImportError:
    HAS_MSVCRT = False


class FileLock:
    """跨平台文件锁。"""

    def __init__(self, file_handle):
        self.file_handle = file_handle

    def __enter__(self):
        if HAS_FCNTL:
            fcntl.flock(self.file_handle.fileno(), fcntl.LOCK_EX)
        elif HAS_MSVCRT:
            # 锁文件首字节（而非当前位置）——追加模式下各进程的"当前位置"
            # 可能不同，会锁到不同字节导致互斥失效。flock 锁整文件不受影响。
            self.file_handle.seek(0)
            msvcrt.locking(
                self.file_handle.fileno(), msvcrt.LK_LOCK, 1,
            )
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if HAS_FCNTL:
            fcntl.flock(self.file_handle.fileno(), fcntl.LOCK_UN)
        elif HAS_MSVCRT:
            try:
                msvcrt.locking(
                    self.file_handle.fileno(), msvcrt.LK_UNLCK, 1,
                )
            except OSError:
                pass
        return False


class EventLogLock:
    """事件日志锁（内存锁 + 文件锁）。"""

    def __init__(self, path: str, memory_lock: threading.Lock):
        self.path = path
        self.memory_lock = memory_lock

    @contextmanager
    def acquire(self):
        with self.memory_lock:
            if self.path == ":memory:":
                # 内存模式：测试专用，不落盘。提供与文件对象同名的接口，
                # 使 append() 的 write/flush/fsync 逻辑无需分支。
                import io
                with io.StringIO() as f:
                    yield f
                return
            # a+ 而非 a：持锁期间需要回读文件尾部以获得权威链尾哈希。
            # 追加模式下 write 仍总是落在文件末尾（seek 不影响写入位置）。
            with open(self.path, "a+", encoding="utf-8") as f:
                with FileLock(f):
                    yield f

    def __enter__(self):
        """支持 `with EventLogLock(...) as f:` 用法（EventLog.append 使用）。"""
        self._cm = self.acquire()
        return self._cm.__enter__()

    def __exit__(self, exc_type, exc_val, exc_tb):
        return self._cm.__exit__(exc_type, exc_val, exc_tb)
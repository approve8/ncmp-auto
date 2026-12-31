"""Cross-process and intra-process file locking helpers (Windows & POSIX stdlib only)."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

_CST = timezone(timedelta(hours=8))
_REGISTRY_LOCK = threading.Lock()
_IN_PROCESS_LOCKS: dict[str, threading.Lock] = {}
_ACTIVE_RUN_LOCKS: set[str] = set()


class FileLockTimeoutError(RuntimeError):
    """Raised when acquiring a file lock times out."""


class TaskAlreadyRunningError(RuntimeError):
    """Raised when another local instance is already executing the task."""

    def __init__(self, message: str, holder_info: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.holder_info: dict[str, Any] = holder_info or {}


def _lock_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _get_thread_lock(key: str) -> threading.Lock:
    with _REGISTRY_LOCK:
        lock = _IN_PROCESS_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _IN_PROCESS_LOCKS[key] = lock
        return lock


def _try_os_lock(fd: int) -> bool:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    else:
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False


def _os_unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


def _open_lock_fd(lock_path: Path) -> int:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    try:
        size = os.fstat(fd).st_size
        if size == 0:
            os.write(fd, b"0")
            os.fsync(fd)
        return fd
    except Exception:
        os.close(fd)
        raise


@contextmanager
def file_lock(
    lock_path: Path,
    *,
    timeout_sec: float = 5.0,
    poll_sec: float = 0.02,
) -> Iterator[None]:
    """Acquire a blocking intra-process + cross-process lock with timeout."""
    key = _lock_key(lock_path)
    tlock = _get_thread_lock(key)
    deadline = time.monotonic() + max(0.0, float(timeout_sec))

    remaining = max(0.0, deadline - time.monotonic())
    if not tlock.acquire(timeout=remaining):
        raise FileLockTimeoutError(f"等待文件锁超时: {lock_path}")

    fd: int | None = None
    locked = False
    try:
        fd = _open_lock_fd(lock_path)
        while True:
            if _try_os_lock(fd):
                locked = True
                break
            if time.monotonic() >= deadline:
                raise FileLockTimeoutError(f"等待跨进程文件锁超时: {lock_path}")
            time.sleep(max(0.005, float(poll_sec)))
        yield
    finally:
        if fd is not None:
            if locked:
                _os_unlock(fd)
            try:
                os.close(fd)
            except OSError:
                pass
        tlock.release()


def _read_holder_info(info_path: Path) -> dict[str, Any]:
    try:
        if info_path.is_file():
            raw = json.loads(info_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except Exception:
        pass
    return {}


def _write_holder_info(info_path: Path, info: dict[str, Any]) -> None:
    try:
        info_path.parent.mkdir(parents=True, exist_ok=True)
        info_path.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _remove_holder_info(info_path: Path) -> None:
    try:
        info_path.unlink(missing_ok=True)
    except OSError:
        pass


def inspect_task_lock(data_dir: str | Path, *, lock_name: str = "ncmp_run.lock") -> dict[str, Any] | None:
    """Probe OS lock state and auto-remove stale crash `.lock.info` metadata."""
    base = Path(data_dir)
    lock_path = base / lock_name
    info_path = base / f"{lock_name}.info"
    key = _lock_key(lock_path)

    with _REGISTRY_LOCK:
        in_proc = key in _ACTIVE_RUN_LOCKS
    if in_proc:
        return _read_holder_info(info_path) or {"pid": os.getpid(), "entry": "in-process"}

    if not lock_path.is_file():
        if info_path.is_file():
            _remove_holder_info(info_path)
        return None

    try:
        fd = _open_lock_fd(lock_path)
    except OSError:
        return _read_holder_info(info_path) or None

    try:
        if _try_os_lock(fd):
            _os_unlock(fd)
            if info_path.is_file():
                _remove_holder_info(info_path)
            return None
        return _read_holder_info(info_path) or {"pid": "?", "entry": "external"}
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


class TaskRunLock:
    """Non-blocking cross-process mutex preventing duplicate local task execution.

    Locks byte 0 of `data_dir/ncmp_run.lock` and stores diagnostic holder metadata
    in a sibling `ncmp_run.lock.info` file so Windows mandatory byte-range locking
    never blocks readers from reporting which instance holds the lock.
    """

    def __init__(
        self,
        data_dir: str | Path,
        *,
        entry: str = "cli",
        account_label: str = "",
        lock_name: str = "ncmp_run.lock",
    ) -> None:
        self.data_dir = Path(data_dir)
        self.lock_path = self.data_dir / lock_name
        self.info_path = self.data_dir / f"{lock_name}.info"
        self.entry = entry
        self.account_label = account_label
        self._key = _lock_key(self.lock_path)
        self._fd: int | None = None
        self._acquired_in_process = False
        self._acquired_os = False

    def _build_conflict_error(self) -> TaskAlreadyRunningError:
        holder = _read_holder_info(self.info_path)
        details: list[str] = []
        if holder.get("pid"):
            details.append(f"PID={holder['pid']}")
        if holder.get("entry"):
            details.append(f"入口={holder['entry']}")
        if holder.get("account"):
            details.append(f"账号={holder['account']}")
        if holder.get("started_at_cst"):
            details.append(f"开始时间={holder['started_at_cst']}")
        suffix = f"（{', '.join(details)}）" if details else ""
        return TaskAlreadyRunningError(
            f"检测到已有本地任务正在运行{suffix}，已阻止重复启动以防冲突。",
            holder_info=holder,
        )

    def acquire(self) -> None:
        with _REGISTRY_LOCK:
            if self._key in _ACTIVE_RUN_LOCKS:
                raise self._build_conflict_error()
            _ACTIVE_RUN_LOCKS.add(self._key)
            self._acquired_in_process = True

        try:
            fd = _open_lock_fd(self.lock_path)
            self._fd = fd
            if not _try_os_lock(fd):
                raise self._build_conflict_error()
            self._acquired_os = True
            _write_holder_info(
                self.info_path,
                {
                    "pid": os.getpid(),
                    "entry": self.entry,
                    "account": self.account_label,
                    "started_at_cst": datetime.now(tz=_CST).strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
        except Exception:
            self.release()
            raise

    def release(self) -> None:
        if self._acquired_os:
            _remove_holder_info(self.info_path)
            if self._fd is not None:
                _os_unlock(self._fd)
            self._acquired_os = False
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        if self._acquired_in_process:
            with _REGISTRY_LOCK:
                _ACTIVE_RUN_LOCKS.discard(self._key)
            self._acquired_in_process = False

    def __enter__(self) -> "TaskRunLock":
        self.acquire()
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()

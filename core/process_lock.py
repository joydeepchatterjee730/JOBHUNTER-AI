from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from core.utils import utc_now_iso


def _pid_alive(pid: int) -> bool:
    """Safely check if a process ID is alive on Windows or POSIX without sending kill signals."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            # ERROR_ACCESS_DENIED (5) means process exists under another token; otherwise not running.
            return kernel32.GetLastError() == 5
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class ProcessLockError(RuntimeError):
    """Raised when another JOBHUNTER AI process already holds the lock."""


@contextmanager
def acquire_process_lock(
    lock_path: Path,
    *,
    owner: str = "jobhunter",
    stale_seconds: int = 7200,
) -> Iterator[bool]:
    """Atomic file lock preventing overlapping scheduler/monitor executions.

    Reclaims stale locks left behind by dead PIDs or crashes older than `stale_seconds`.
    Yields True if lock acquired, or raises ProcessLockError if held by an active process.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    acquired = False
    for _ in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(
                    {"owner": owner, "pid": os.getpid(), "acquired_at": utc_now_iso(), "ts": time.time()},
                    fh,
                )
            acquired = True
            break
        except FileExistsError:
            stale = False
            try:
                data = json.loads(lock_path.read_text(encoding="utf-8"))
                pid = int(data.get("pid") or 0)
                age = time.time() - float(data.get("ts") or 0.0)
                if age > stale_seconds or (pid and not _pid_alive(pid)):
                    stale = True
            except Exception:
                # Corrupt/empty lock file older than stale grace period
                try:
                    stale = (time.time() - lock_path.stat().st_mtime) > 60
                except OSError:
                    stale = True
            if stale:
                try:
                    lock_path.unlink(missing_ok=True)
                    continue
                except OSError:
                    pass
            raise ProcessLockError(f"Lock already held by another active run: {lock_path}")

    if not acquired:
        raise ProcessLockError(f"Could not acquire lock: {lock_path}")

    try:
        yield True
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass

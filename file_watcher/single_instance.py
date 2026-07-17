"""Single-instance guard for the backend process.

Prevents two backend instances from ever running the file watcher pipeline
concurrently. This matters because the desktop app's shutdown path isn't
100% reliable at killing its Python sidecar (observed: quitting via a macOS
"quit" Apple Event can terminate the Tauri frontend process while leaving
the sidecar running as an orphan, reparented to pid 1). If the app is then
relaunched, the new instance's backend would otherwise start a second
`FolderWatcher` against the same watched folder alongside the orphaned
one -- each independently extracting, classifying, and moving the same
dropped file, which looks like intermittent duplicate filing to the user.

This is a single-user desktop app: there is never a legitimate reason for
two real instances to run at once, so on startup we simply reclaim the lock
from whatever process currently holds it (killing it first if it's still
alive) rather than refusing to start.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger("file_watcher.single_instance")

_STALE_WAIT_SECONDS = 5.0
_POLL_INTERVAL_SECONDS = 0.2

try:
    import fcntl

    _HAVE_FCNTL = True
except ImportError:  # Windows
    _HAVE_FCNTL = False


def _try_lock_nonblocking(fd: int) -> bool:
    if _HAVE_FCNTL:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
    import msvcrt

    try:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False


def _lock_blocking(fd: int) -> None:
    if _HAVE_FCNTL:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return
    import msvcrt

    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, just owned by someone else -- treat as alive
    return True


def _read_pid(fd: int) -> Optional[int]:
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        raw = os.read(fd, 64).decode("utf-8", errors="ignore").strip()
        return int(raw) if raw else None
    except (OSError, ValueError):
        return None


def _write_pid(fd: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    os.write(fd, str(os.getpid()).encode("utf-8"))
    os.fsync(fd)


def _terminate_and_wait(pid: int) -> None:
    import signal

    logger.warning(
        "Another backend instance (pid %d) is already holding the single-instance "
        "lock -- terminating it before starting, to avoid two instances watching "
        "the same folder.",
        pid,
    )
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return

    deadline = time.monotonic() + _STALE_WAIT_SECONDS
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(_POLL_INTERVAL_SECONDS)

    if not _pid_alive(pid):
        return

    logger.warning("pid %d did not exit after SIGTERM within %.1fs; sending SIGKILL", pid, _STALE_WAIT_SECONDS)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return

    deadline = time.monotonic() + _STALE_WAIT_SECONDS
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(_POLL_INTERVAL_SECONDS)


def acquire_or_replace(lock_path: Path) -> int:
    """Acquires an exclusive lock at `lock_path`, reclaiming it from whatever
    process currently holds it (if that process is still alive) rather than
    failing to start.

    Returns an open file descriptor the caller must keep referenced for the
    life of the process (e.g. assign to a module-level global) -- the OS
    releases the lock automatically when that descriptor closes, including
    on a crash or SIGKILL, so there is no separate lock-file cleanup step.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)

    if _try_lock_nonblocking(fd):
        _write_pid(fd)
        return fd

    stale_pid = _read_pid(fd)
    if stale_pid and _pid_alive(stale_pid):
        _terminate_and_wait(stale_pid)

    # Either the old holder has now exited (lock released by the OS the
    # moment its fd closed) or it was never alive to begin with -- this
    # should return immediately, not actually block.
    _lock_blocking(fd)
    _write_pid(fd)
    return fd

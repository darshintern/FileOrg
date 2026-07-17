"""Shared, dependency-free helpers for filtering and identifying files.

Used by both the live watcher and the crash-recovery reconciliation so the
two code paths can never disagree about what counts as a "real" file.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
from pathlib import Path

_HASH_CHUNK_SIZE = 1024 * 1024  # 1 MB


def is_ignored(path: str | os.PathLike, ignored_patterns: list[str]) -> bool:
    """True if the file name matches any of the configured glob patterns."""
    name = Path(path).name
    return any(fnmatch.fnmatch(name, pattern) for pattern in ignored_patterns)


def is_allowed_extension(path: str | os.PathLike, allowed_extensions: list[str]) -> bool:
    ext = Path(path).suffix.lower()
    return ext in {e.lower() for e in allowed_extensions}


def exceeds_max_size(size_bytes: int, max_file_size_mb: float) -> bool:
    return size_bytes > max_file_size_mb * 1024 * 1024


def get_file_id(path: str | os.PathLike) -> str:
    """A stable-ish identifier for a file, robust to being renamed in place.

    Uses (device, inode) which is populated on macOS/Linux natively and on
    Windows via GetFileInformationByHandle since Python 3.5's os.stat.
    Falls back to the absolute path if stat fails (e.g. race on delete).
    """
    try:
        st = os.stat(path)
        return f"{st.st_dev}:{st.st_ino}"
    except OSError:
        return str(Path(path).resolve())


def compute_file_hash(path: str | os.PathLike) -> str | None:
    """SHA-256 of file contents, streamed in chunks. None if unreadable."""
    hasher = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while chunk := f.read(_HASH_CHUNK_SIZE):
                hasher.update(chunk)
    except OSError:
        return None
    return hasher.hexdigest()


def is_file_locked(path: str | os.PathLike) -> bool:
    """Best-effort check for whether another process has the file open
    exclusively. Behavior differs by OS:

    - Windows: opening a file that another process holds exclusively (e.g.
      Word/Excel while saving) raises PermissionError.
    - macOS/Linux: POSIX advisory locks don't block a plain open(), so this
      mostly catches permission errors instead. Combined with the settle
      check (stable size/mtime), this is sufficient in practice.
    """
    try:
        with open(path, "rb"):
            return False
    except (PermissionError, OSError):
        return True

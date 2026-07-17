"""Step 4: physically moves a classified file into its category folder (or
a staging area for anything still awaiting review), maintaining an undo
log. Does not extract text or classify anything -- it only acts on a
`ClassificationResult` Step 3 already produced.

This is a self-contained, more thoroughly hardened mover (atomic same-
volume moves, cross-volume copy-verify-delete, locked-file retry/backoff,
disk-full/permission classification, content-hash duplicate detection)
than the simpler `file_mover.py` the already-shipped desktop app's
`pipeline_runtime.py` uses in production. It's wired into `main.py`
(the CLI-only pipeline demo) rather than into the desktop app, so this
richer safety behavior can be adopted and tested without touching the
already-shipped GUI path.
"""

from __future__ import annotations

import errno
import logging
import shutil
import time
from pathlib import Path
from typing import Callable, Optional

from .app_db import AppDatabase
from .collision import find_duplicate, same_volume, unique_destination
from .config import WatcherConfig
from .filters import compute_file_hash, is_file_locked
from .models import ClassificationResult, DecisionPath, MoveResult, MoveStatus

logger = logging.getLogger("file_watcher.mover")


class FileLockedError(Exception):
    """Raised internally when a file is still locked after exhausting retries."""


def classify_os_error(exc: OSError) -> MoveStatus:
    """Maps an OSError raised during a move attempt to the specific failure
    status the spec calls for, so disk-full and permission problems get
    distinct, actionable statuses instead of a generic failure.
    """
    if exc.errno == errno.ENOSPC:
        return MoveStatus.FAILED_DISK_FULL
    if isinstance(exc, PermissionError) or exc.errno in (errno.EACCES, errno.EPERM):
        return MoveStatus.FAILED_PERMISSION
    return MoveStatus.FAILED_OTHER


def safe_move(
    src: Path,
    dest: Path,
    *,
    source_hash: str | None = None,
    lock_retry_attempts: int = 5,
    lock_retry_delay_seconds: float = 0.5,
    force_copy_verify: bool = False,
) -> None:
    """Moves `src` to the exact path `dest` (the caller has already resolved
    naming collisions). Atomic (`os.rename`) when both paths are on the
    same volume; otherwise copy-then-verify-then-delete, so the source is
    never removed before the copy's content hash is confirmed to match.

    Raises `FileLockedError` if `src` is still locked/in-use after
    exhausting the retry budget, or `OSError` (errno set) for disk-full,
    permission, or other I/O failures -- callers classify those with
    `classify_os_error`.
    """
    for attempt in range(lock_retry_attempts + 1):
        if not is_file_locked(src):
            break
        if attempt == lock_retry_attempts:
            raise FileLockedError(f"{src} is still locked after {lock_retry_attempts} retries")
        time.sleep(lock_retry_delay_seconds * (attempt + 1))

    if not force_copy_verify and same_volume(src, dest.parent):
        try:
            src.rename(dest)
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            # Turned out to be cross-device despite the same_volume check
            # (rare, e.g. bind mounts) -- fall through to copy-verify-delete.

    src_hash = source_hash or compute_file_hash(src)
    try:
        shutil.copy2(str(src), str(dest))
    except OSError:
        # Don't leave a partial copy behind; the source is untouched either way.
        Path(dest).unlink(missing_ok=True)
        raise

    if compute_file_hash(dest) != src_hash:
        Path(dest).unlink(missing_ok=True)
        raise OSError(f"Copy verification failed: {dest} did not match {src} after copy")

    src.unlink()


class FileMoverService:
    """Given a Step 3 `ClassificationResult`, moves the underlying file into
    place and returns a structured `MoveResult`. One failure never blocks
    the rest of the queue -- every `move()` call is independent.
    """

    def __init__(
        self,
        config: WatcherConfig,
        app_db: AppDatabase,
        taxonomy=None,
        base_organized_folder: str | Path | None = None,
        on_first_file_in_category: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.config = config
        self.db = app_db
        self.taxonomy = taxonomy
        self.base_organized_folder = Path(base_organized_folder or config.resolved_organized_root())
        self.staging_folder = self.base_organized_folder / config.review_staging_folder_name
        self._on_first_file_in_category = on_first_file_in_category
        self._halted_reason: Optional[str] = None

    @property
    def halted(self) -> bool:
        """True once a disk-full condition has been hit -- further calls to
        `move()` short-circuit with FAILED_DISK_FULL instead of retrying
        endlessly against a full disk."""
        return self._halted_reason is not None

    def reset_halted(self) -> None:
        self._halted_reason = None

    def _destination_dir(self, classification: ClassificationResult) -> Path:
        if classification.decision_path == DecisionPath.AUTO_FILED:
            category = self.taxonomy.get(classification.category) if self.taxonomy else None
            category_path = category.path if category is not None else (classification.category or "Uncategorized")
            return self.base_organized_folder / category_path
        return self.staging_folder

    def move(self, classification: ClassificationResult) -> MoveResult:
        source = Path(classification.source_path)

        if self._halted_reason:
            return MoveResult(
                source_path=str(source), status=MoveStatus.FAILED_DISK_FULL,
                category=classification.category, error=f"Mover halted: {self._halted_reason}",
            )

        if not source.exists():
            return MoveResult(
                source_path=str(source), status=MoveStatus.FAILED_OTHER,
                category=classification.category, error="Source file no longer exists",
            )

        try:
            dest_dir = self._destination_dir(classification)
            category_was_empty = not (dest_dir.is_dir() and any(dest_dir.iterdir()))
            dest_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            status = classify_os_error(exc)
            if status == MoveStatus.FAILED_DISK_FULL:
                self._halted_reason = "disk full while creating destination folder"
            logger.error("Could not prepare destination folder for %s: %s", source, exc)
            return MoveResult(source_path=str(source), status=status, category=classification.category, error=str(exc))

        source_hash = compute_file_hash(source)

        duplicate = find_duplicate(dest_dir, source.name, source_hash)
        if duplicate is not None:
            if self.config.duplicate_file_behavior == "delete_source":
                try:
                    source.unlink()
                except OSError as exc:
                    logger.warning("Could not delete duplicate source %s: %s", source, exc)
            else:
                logger.info("Duplicate, not moved: %s already present as %s", source, duplicate)
            return MoveResult(
                source_path=str(source), status=MoveStatus.DUPLICATE_SKIPPED,
                dest_path=str(duplicate), final_filename=duplicate.name, category=classification.category,
            )

        dest = unique_destination(dest_dir, source.name)
        renamed = dest.name != source.name

        try:
            safe_move(
                source, dest,
                source_hash=source_hash,
                lock_retry_attempts=self.config.lock_retry_attempts,
                lock_retry_delay_seconds=self.config.lock_retry_delay_seconds,
                force_copy_verify=self.config.force_copy_verify,
            )
        except FileLockedError as exc:
            logger.warning("Leaving file in place, still locked: %s", exc)
            return MoveResult(source_path=str(source), status=MoveStatus.FAILED_LOCKED, category=classification.category, error=str(exc))
        except OSError as exc:
            status = classify_os_error(exc)
            if status == MoveStatus.FAILED_DISK_FULL:
                self._halted_reason = "disk full while moving a file"
            logger.error("Move failed (%s): %s -> %s: %s", status.value, source, dest, exc)
            return MoveResult(source_path=str(source), status=status, category=classification.category, error=str(exc))

        move_id = self.db.add_undo_entry(
            original_path=str(source), dest_path=str(dest),
            category=classification.category or "_Needs Review", content_hash=source_hash,
        )

        if category_was_empty and self._on_first_file_in_category and classification.decision_path == DecisionPath.AUTO_FILED:
            try:
                self._on_first_file_in_category(classification.category)
            except Exception:  # noqa: BLE001 -- a caller-supplied hook must never break the move it's reacting to
                logger.exception("on_first_file_in_category callback failed for %s", classification.category)

        status = MoveStatus.COLLISION_RENAMED if renamed else MoveStatus.MOVED
        return MoveResult(
            source_path=str(source), status=status, move_id=move_id,
            dest_path=str(dest), final_filename=dest.name, category=classification.category,
        )

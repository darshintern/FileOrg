"""Step 4 undo: reverses a previously-logged move, reusing the same
collision-safe mechanics a forward move uses (`mover.safe_move`). Reads and
writes entirely through `AppDatabase`'s SQLite-backed `undo_log` table, so
`undo_move` works correctly even if the app was restarted between the
original move and the undo request -- nothing here depends on in-memory
state from that original move.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from .app_db import AppDatabase
from .collision import unique_destination
from .config import WatcherConfig
from .filters import compute_file_hash
from .models import MoveStatus, UndoResult, UndoStatus
from .mover import FileLockedError, classify_os_error, safe_move

logger = logging.getLogger("file_watcher.undo")

_OS_ERROR_TO_UNDO_STATUS = {
    MoveStatus.FAILED_DISK_FULL: UndoStatus.FAILED_DISK_FULL,
    MoveStatus.FAILED_PERMISSION: UndoStatus.FAILED_PERMISSION,
    MoveStatus.FAILED_OTHER: UndoStatus.FAILED_OTHER,
}


def get_recent_moves(app_db: AppDatabase, limit: int = 20) -> list[dict]:
    """Every logged move (undone or not), most recent first -- backs the
    desktop app's undo list ("View 3")."""
    return app_db.list_undo_log(limit=limit)


def undo_move(
    app_db: AppDatabase,
    move_id: int,
    config: Optional[WatcherConfig] = None,
    confirm_recreate_missing_parent: bool = False,
) -> UndoResult:
    """Moves a previously-logged move's file back to its original path and
    marks the log entry as reverted.

    Safe to call after a full app restart: `move_id` is looked up fresh from
    `app_db` each time. If the original folder no longer exists (e.g. the
    watched folder itself was deleted or renamed since the move), this
    fails gracefully with `FAILED_ORIGINAL_PARENT_MISSING` rather than
    silently recreating it -- pass `confirm_recreate_missing_parent=True`
    only once the user has explicitly confirmed that's what they want.
    """
    entry = app_db.get_undo_entry(move_id)
    if entry is None:
        return UndoResult(move_id=move_id, status=UndoStatus.NOT_FOUND)
    if entry["undone"]:
        return UndoResult(move_id=move_id, status=UndoStatus.ALREADY_UNDONE)

    current_path = Path(entry["dest_path"])
    original_path = Path(entry["original_path"])

    if not current_path.exists():
        return UndoResult(
            move_id=move_id, status=UndoStatus.FAILED_SOURCE_MISSING,
            error=f"Moved file no longer exists at {current_path}",
        )

    if not original_path.parent.exists():
        if not confirm_recreate_missing_parent:
            return UndoResult(
                move_id=move_id, status=UndoStatus.FAILED_ORIGINAL_PARENT_MISSING,
                error=(
                    f"Original folder no longer exists: {original_path.parent} "
                    "(retry with confirm_recreate_missing_parent=True to recreate it)"
                ),
            )
        original_path.parent.mkdir(parents=True, exist_ok=True)

    source_hash = compute_file_hash(current_path)
    dest = unique_destination(original_path.parent, original_path.name)

    lock_retry_attempts = config.lock_retry_attempts if config else 5
    lock_retry_delay_seconds = config.lock_retry_delay_seconds if config else 0.5
    force_copy_verify = config.force_copy_verify if config else False

    try:
        safe_move(
            current_path, dest,
            source_hash=source_hash,
            lock_retry_attempts=lock_retry_attempts,
            lock_retry_delay_seconds=lock_retry_delay_seconds,
            force_copy_verify=force_copy_verify,
        )
    except FileLockedError as exc:
        logger.warning("Undo left file in place, still locked: %s", exc)
        return UndoResult(move_id=move_id, status=UndoStatus.FAILED_LOCKED, error=str(exc))
    except OSError as exc:
        status = _OS_ERROR_TO_UNDO_STATUS[classify_os_error(exc)]
        logger.error("Undo failed (%s) for move %s: %s", status.value, move_id, exc)
        return UndoResult(move_id=move_id, status=status, error=str(exc))

    app_db.mark_undo_done(move_id)
    logger.info("Undid move %s: %s -> %s", move_id, current_path, dest)
    return UndoResult(move_id=move_id, status=UndoStatus.RESTORED, restored_path=str(dest))

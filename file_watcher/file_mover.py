"""Physically moves files -- used for auto-filing, review-queue confirmation,
staging files awaiting review, and undoing a prior move. Kept as a single
tiny module so every move in the app goes through the same collision-safe
logic.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

logger = logging.getLogger("file_watcher.file_mover")


def _unique_destination(dest_dir: Path, filename: str) -> Path:
    """If `dest_dir/filename` already exists, appends " (1)", " (2)", etc.
    before the extension until a free name is found.
    """
    candidate = dest_dir / filename
    if not candidate.exists():
        return candidate

    stem, suffix = Path(filename).stem, Path(filename).suffix
    counter = 1
    while True:
        candidate = dest_dir / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def move_file(src: str | Path, dest_dir: str | Path) -> Path:
    """Moves `src` into `dest_dir` (created if needed), renaming on
    collision. Returns the final destination path. Raises FileNotFoundError
    if `src` no longer exists (e.g. the user moved/deleted it externally
    between detection and processing).
    """
    src_path = Path(src)
    dest_dir_path = Path(dest_dir)
    if not src_path.exists():
        raise FileNotFoundError(f"Source file no longer exists: {src_path}")

    dest_dir_path.mkdir(parents=True, exist_ok=True)
    destination = _unique_destination(dest_dir_path, src_path.name)
    shutil.move(str(src_path), str(destination))
    logger.info("Moved %s -> %s", src_path, destination)
    return destination


def undo_move(current_path: str | Path, original_path: str | Path) -> Path:
    """Moves a file from where it currently is back to where it was
    originally, for the undo log. If something already occupies the
    original path, the restored file is renamed to avoid clobbering it.
    """
    current = Path(current_path)
    original = Path(original_path)
    if not current.exists():
        raise FileNotFoundError(f"File to undo no longer exists at: {current}")

    original.parent.mkdir(parents=True, exist_ok=True)
    destination = _unique_destination(original.parent, original.name)
    shutil.move(str(current), str(destination))
    logger.info("Undid move: %s -> %s", current, destination)
    return destination

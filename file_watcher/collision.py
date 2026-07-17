"""Naming-collision and duplicate-detection rules for physically moving a
file, isolated from `mover.py` so the exact same rules govern a forward
move and an undo (reverse move) -- both need "don't clobber an existing
file" and "skip it if it's actually the same file" to behave identically.
"""

from __future__ import annotations

import os
from pathlib import Path

from .filters import compute_file_hash


def unique_destination(dest_dir: str | Path, filename: str) -> Path:
    """If `dest_dir/filename` already exists, appends " (1)", " (2)", etc.
    before the extension until a free name is found.

    Callers should rule out the duplicate-file case first (see
    `find_duplicate`) -- this function only knows how to avoid overwriting,
    not whether the collision is actually the same content.
    """
    dest_dir = Path(dest_dir)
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


def find_duplicate(dest_dir: str | Path, filename: str, source_hash: str | None) -> Path | None:
    """Returns the path of a byte-identical file already occupying
    `dest_dir/filename`, or None if that slot is free or occupied by
    genuinely different content (a real naming collision, not a duplicate).
    """
    if source_hash is None:
        return None
    existing = Path(dest_dir) / filename
    if not existing.exists():
        return None
    if compute_file_hash(existing) == source_hash:
        return existing
    return None


def same_volume(path_a: str | Path, path_b: str | Path) -> bool:
    """True if both paths are known to live on the same filesystem/volume,
    meaning an `os.rename` between them can be atomic. Either path may not
    exist yet (e.g. a destination file that hasn't been created), so this
    walks up to the nearest existing ancestor of each before comparing
    device numbers.
    """

    def device_of(p: Path) -> int:
        p = Path(p)
        while not p.exists():
            parent = p.parent
            if parent == p:
                break
            p = parent
        return os.stat(p).st_dev

    return device_of(path_a) == device_of(path_b)

"""Persistence of "last known files" for crash-recovery reconciliation.

On startup, FolderWatcher compares the current contents of each watched
directory against this store to catch files that were added, changed, or
removed while the process wasn't running, then emits the corresponding
FileEvents before it starts listening for live changes.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from .filters import compute_file_hash, exceeds_max_size, get_file_id, is_allowed_extension, is_ignored
from .models import EventType, FileEvent

logger = logging.getLogger("file_watcher.state_store")


@dataclass
class _KnownFile:
    file_id: str
    size: int
    mtime: float
    content_hash: str | None


class StateStore:
    def __init__(self, state_file: Path) -> None:
        self.state_file = Path(state_file)

    def load(self) -> dict[str, _KnownFile]:
        if not self.state_file.exists():
            return {}
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read state file %s (%s); starting fresh", self.state_file, exc)
            return {}
        return {path: _KnownFile(**record) for path, record in raw.items()}

    def save(self, known_files: dict[str, _KnownFile]) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {path: vars(kf) for path, kf in known_files.items()}
        tmp_path = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp_path.replace(self.state_file)

    def _scan(
        self,
        watch_paths: list[str],
        recursive: bool | dict[str, bool],
        allowed_extensions: list[str],
        ignored_patterns: list[str],
        max_file_size_mb: float,
    ) -> dict[str, os.stat_result]:
        found: dict[str, os.stat_result] = {}
        for base in watch_paths:
            base_path = Path(base)
            if not base_path.exists():
                logger.error("Watched path does not exist: %s", base_path)
                continue
            use_recursive = recursive.get(base, True) if isinstance(recursive, dict) else recursive
            iterator = base_path.rglob("*") if use_recursive else base_path.iterdir()
            for candidate in iterator:
                if not candidate.is_file():
                    continue
                if is_ignored(candidate, ignored_patterns):
                    continue
                if not is_allowed_extension(candidate, allowed_extensions):
                    continue
                try:
                    st = candidate.stat()
                except OSError:
                    continue
                if exceeds_max_size(st.st_size, max_file_size_mb):
                    logger.warning("Skipping oversized file during reconciliation: %s (%d bytes)", candidate, st.st_size)
                    continue
                found[str(candidate.resolve())] = st
        return found

    def reconcile(
        self,
        watch_paths: list[str],
        recursive: bool | dict[str, bool],
        allowed_extensions: list[str],
        ignored_patterns: list[str],
        max_file_size_mb: float,
    ) -> list[FileEvent]:
        previous = self.load()
        current = self._scan(watch_paths, recursive, allowed_extensions, ignored_patterns, max_file_size_mb)

        events: list[FileEvent] = []
        new_state: dict[str, _KnownFile] = {}

        for path, st in current.items():
            prior = previous.get(path)
            if prior is not None and prior.size == st.st_size and prior.mtime == st.st_mtime:
                new_state[path] = prior
                continue

            content_hash = compute_file_hash(path)
            if prior is not None and prior.content_hash == content_hash:
                # Metadata changed but content is identical -- not reprocessed.
                new_state[path] = _KnownFile(prior.file_id, st.st_size, st.st_mtime, content_hash)
                continue

            event_type = EventType.CREATED if prior is None else EventType.MODIFIED
            file_id = get_file_id(path)
            events.append(
                FileEvent(
                    path=path,
                    event_type=event_type,
                    extension=Path(path).suffix.lower(),
                    size_bytes=st.st_size,
                    created_at=st.st_ctime,
                    modified_at=st.st_mtime,
                    file_id=file_id,
                    content_hash=content_hash,
                )
            )
            new_state[path] = _KnownFile(file_id, st.st_size, st.st_mtime, content_hash)

        for path, prior in previous.items():
            if path not in current:
                events.append(
                    FileEvent(
                        path=path,
                        event_type=EventType.DELETED,
                        extension=Path(path).suffix.lower(),
                        size_bytes=prior.size,
                        created_at=0.0,
                        modified_at=prior.mtime,
                        file_id=prior.file_id,
                        content_hash=None,
                    )
                )

        self.save(new_state)
        return events

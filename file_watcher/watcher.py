"""Core FolderWatcher: OS-level fs events -> debounced, deduped FileEvents."""

from __future__ import annotations

import logging
import os
import queue
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .config import WatcherConfig
from .filters import compute_file_hash, exceeds_max_size, get_file_id, is_allowed_extension, is_file_locked, is_ignored
from .models import EventType, FileEvent
from .state_store import StateStore

logger = logging.getLogger("file_watcher.watcher")

EventCallback = Callable[[FileEvent], None]

_MAX_LOCK_RETRIES = 30  # combined with debounce_seconds, an upper bound on how long we wait on a locked file


@dataclass
class _PendingCheck:
    timer: threading.Timer
    last_stat: tuple[int, float]
    retries: int = 0


@dataclass
class _KnownRecord:
    content_hash: str
    file_id: str
    size: int
    mtime: float


class _Handler(FileSystemEventHandler):
    def __init__(self, watcher: "FolderWatcher") -> None:
        self._watcher = watcher

    def on_created(self, event) -> None:
        if not event.is_directory:
            self._watcher._handle_fs_event(event.src_path)

    def on_modified(self, event) -> None:
        if not event.is_directory:
            self._watcher._handle_fs_event(event.src_path)

    def on_deleted(self, event) -> None:
        if not event.is_directory:
            self._watcher._handle_deleted(event.src_path)

    def on_moved(self, event) -> None:
        if event.is_directory:
            return
        # Covers temp-file-then-rename saves: the temp name was filtered out
        # upstream so it was never tracked, and _handle_deleted is a no-op
        # for untracked paths. The destination is treated as a fresh signal.
        self._watcher._handle_deleted(event.src_path)
        self._watcher._handle_fs_event(event.dest_path)


class FolderWatcher:
    """Watches configured directories and emits settled FileEvents.

    Usage:
        watcher = FolderWatcher(config)
        watcher.on_event(lambda evt: print(evt))
        watcher.start()
        ...
        watcher.stop()
    """

    def __init__(self, config: WatcherConfig) -> None:
        self.config = config
        self._callbacks: list[EventCallback] = []
        self._queue: "queue.Queue[FileEvent | None]" = queue.Queue()
        self._lock = threading.RLock()
        self._pending: dict[str, _PendingCheck] = {}
        self._known: dict[str, _KnownRecord] = {}
        self._warned_oversized: set[str] = set()
        self._observer: Observer | None = None
        self._dispatcher_thread: threading.Thread | None = None
        self._state_store = StateStore(config.resolved_state_file())
        self._started = False

    # -- public API ---------------------------------------------------

    def on_event(self, callback: EventCallback) -> None:
        self._callbacks.append(callback)

    def start(self) -> None:
        if self._started:
            return

        valid_paths = []
        for wp in self.config.watch_paths:
            if not Path(wp).is_dir():
                logger.error("Watched path does not exist or is not a directory: %s", wp)
                continue
            valid_paths.append(wp)
        if not valid_paths:
            logger.error("No valid watch paths configured; watcher will not start")
            return

        self._dispatcher_thread = threading.Thread(target=self._dispatch_loop, daemon=True, name="file-watcher-dispatch")
        self._dispatcher_thread.start()

        self._reconcile_on_startup(valid_paths)

        self._observer = Observer()
        handler = _Handler(self)
        for wp in valid_paths:
            recursive = self.config.recursive_overrides.get(wp, self.config.recursive)
            self._observer.schedule(handler, wp, recursive=recursive)
        self._observer.start()

        self._started = True
        logger.info("FolderWatcher started, watching: %s", valid_paths)

    def stop(self) -> None:
        if not self._started:
            return

        if self._observer is not None:
            self._observer.stop()
            self._observer.join()

        with self._lock:
            pending_paths = list(self._pending.keys())
            for path in pending_paths:
                self._pending.pop(path).timer.cancel()

        # Flush: give anything still mid-debounce one last synchronous check
        # rather than silently dropping it on shutdown.
        for path in pending_paths:
            try:
                st = os.stat(path)
            except OSError:
                continue
            if exceeds_max_size(st.st_size, self.config.max_file_size_mb) or is_file_locked(path):
                continue
            self._emit_settled(path, st)

        self._queue.put(None)
        if self._dispatcher_thread is not None:
            self._dispatcher_thread.join(timeout=5)

        self._started = False
        logger.info("FolderWatcher stopped")

    # -- startup reconciliation -----------------------------------------

    def _reconcile_on_startup(self, valid_paths: list[str]) -> None:
        recursive_map = {wp: self.config.recursive_overrides.get(wp, self.config.recursive) for wp in valid_paths}
        events = self._state_store.reconcile(
            valid_paths,
            recursive_map,
            self.config.allowed_extensions,
            self.config.ignored_patterns,
            self.config.max_file_size_mb,
        )
        state = self._state_store.load()
        with self._lock:
            for path, kf in state.items():
                if kf.content_hash is not None:
                    self._known[path] = _KnownRecord(kf.content_hash, kf.file_id, kf.size, kf.mtime)
        for event in events:
            logger.info("Reconciled on startup: %s %s", event.event_type.value, event.path)
            self._queue.put(event)

    # -- live event handling ---------------------------------------------

    def _handle_fs_event(self, path: str) -> None:
        if is_ignored(path, self.config.ignored_patterns):
            return
        if not is_allowed_extension(path, self.config.allowed_extensions):
            return
        try:
            st = os.stat(path)
        except OSError:
            return  # vanished before we could stat it (e.g. raced with a rename)

        if exceeds_max_size(st.st_size, self.config.max_file_size_mb):
            if path not in self._warned_oversized:
                logger.warning("Skipping oversized file (%d bytes > %.0fMB limit): %s", st.st_size, self.config.max_file_size_mb, path)
                self._warned_oversized.add(path)
            return
        self._warned_oversized.discard(path)

        self._schedule_check(path, (st.st_size, st.st_mtime))

    def _handle_deleted(self, path: str) -> None:
        with self._lock:
            pending = self._pending.pop(path, None)
            record = self._known.pop(path, None)
        if pending is not None:
            pending.timer.cancel()
        if record is None:
            return  # never fully settled/tracked (e.g. a filtered temp file) -- nothing to report

        event = FileEvent(
            path=str(Path(path)),
            event_type=EventType.DELETED,
            extension=Path(path).suffix.lower(),
            size_bytes=record.size,
            created_at=0.0,
            modified_at=record.mtime,
            file_id=record.file_id,
            content_hash=None,
        )
        self._queue.put(event)
        logger.info("deleted: %s", event.path)

    def _schedule_check(self, path: str, stat_snapshot: tuple[int, float]) -> None:
        with self._lock:
            existing = self._pending.get(path)
            if existing is not None:
                existing.timer.cancel()
            timer = threading.Timer(self.config.debounce_seconds, self._check_stable, args=(path,))
            timer.daemon = True
            self._pending[path] = _PendingCheck(timer=timer, last_stat=stat_snapshot)
            timer.start()

    def _check_stable(self, path: str) -> None:
        with self._lock:
            pending = self._pending.get(path)
        if pending is None:
            return

        try:
            st = os.stat(path)
        except OSError:
            with self._lock:
                self._pending.pop(path, None)
            return  # deleted or renamed away mid-debounce

        current_stat = (st.st_size, st.st_mtime)
        if current_stat != pending.last_stat:
            # Still being written -- extend the debounce window.
            self._schedule_check(path, current_stat)
            return

        if is_file_locked(path):
            retries = pending.retries + 1
            if retries > _MAX_LOCK_RETRIES:
                logger.warning("Giving up on locked file after %d retries: %s", retries, path)
                with self._lock:
                    self._pending.pop(path, None)
                return
            with self._lock:
                timer = threading.Timer(self.config.debounce_seconds, self._check_stable, args=(path,))
                timer.daemon = True
                self._pending[path] = _PendingCheck(timer=timer, last_stat=current_stat, retries=retries)
                timer.start()
            return

        with self._lock:
            self._pending.pop(path, None)
        self._emit_settled(path, st)

    def _emit_settled(self, path: str, st: os.stat_result) -> None:
        content_hash = compute_file_hash(path)
        if content_hash is None:
            return  # vanished or became unreadable right at the finish line

        with self._lock:
            prior = self._known.get(path)
            if prior is not None and prior.content_hash == content_hash:
                # Metadata churned (e.g. touch, re-save with identical content) but
                # content didn't change -- don't reprocess.
                self._known[path] = _KnownRecord(content_hash, prior.file_id, st.st_size, st.st_mtime)
                return
            event_type = EventType.CREATED if prior is None else EventType.MODIFIED
            file_id = get_file_id(path)
            self._known[path] = _KnownRecord(content_hash, file_id, st.st_size, st.st_mtime)

        event = FileEvent(
            path=str(Path(path).resolve()),
            event_type=event_type,
            extension=Path(path).suffix.lower(),
            size_bytes=st.st_size,
            created_at=st.st_ctime,
            modified_at=st.st_mtime,
            file_id=file_id,
            content_hash=content_hash,
        )
        self._queue.put(event)
        logger.info("%s: %s (%d bytes)", event.event_type.value, event.path, event.size_bytes)

    # -- dispatch ---------------------------------------------------------

    def _dispatch_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                break
            for callback in self._callbacks:
                try:
                    callback(item)
                except Exception:
                    logger.exception("Callback raised while handling event for %s", item.path)

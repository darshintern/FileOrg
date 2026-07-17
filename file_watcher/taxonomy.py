"""User-maintained category taxonomy: a human-editable YAML file mapping
category names to folder paths, descriptions, and keywords. Supports
hot-reload (a background thread polls the file's mtime) and programmatic
CRUD for a future review-queue UI.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Callable

import yaml

logger = logging.getLogger("file_watcher.taxonomy")


@dataclass(frozen=True)
class Category:
    name: str
    path: str
    description: str = ""
    keywords: list[str] = field(default_factory=list)

    def embedding_text(self) -> str:
        """The text embedded to produce this category's base reference vector."""
        parts = [self.description.strip()] if self.description.strip() else []
        if self.keywords:
            parts.append(", ".join(self.keywords))
        return ". ".join(parts) if parts else self.name


class TaxonomyManager:
    def __init__(self, taxonomy_file: str | Path, reload_interval: float = 2.0) -> None:
        self.taxonomy_file = Path(taxonomy_file)
        self.reload_interval = reload_interval
        self._lock = threading.RLock()
        self._categories: dict[str, Category] = {}
        self._last_mtime: float | None = None
        self._on_change_callbacks: list[Callable[[], None]] = []
        self._watch_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self.reload()

    # -- reading ------------------------------------------------------

    def categories(self) -> list[Category]:
        with self._lock:
            return list(self._categories.values())

    def get(self, name: str) -> Category | None:
        with self._lock:
            return self._categories.get(name)

    def on_change(self, callback: Callable[[], None]) -> None:
        self._on_change_callbacks.append(callback)

    # -- loading --------------------------------------------------------

    def reload(self) -> bool:
        """Reloads from disk. Returns True if the set of categories changed."""
        if not self.taxonomy_file.exists():
            logger.warning("Taxonomy file not found: %s -- no categories loaded", self.taxonomy_file)
            with self._lock:
                changed = bool(self._categories)
                self._categories = {}
            if changed:
                self._notify()
            return changed

        try:
            raw = yaml.safe_load(self.taxonomy_file.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            logger.error("Failed to parse taxonomy file %s: %s -- keeping previous categories", self.taxonomy_file, exc)
            return False

        entries = raw.get("categories", []) if isinstance(raw, dict) else None
        if not isinstance(entries, list):
            logger.error("Taxonomy file %s: 'categories' must be a list -- keeping previous categories", self.taxonomy_file)
            return False

        new_categories: dict[str, Category] = {}
        for entry in entries:
            try:
                category = Category(
                    name=entry["name"],
                    path=entry["path"],
                    description=entry.get("description", ""),
                    keywords=list(entry.get("keywords") or []),
                )
            except (KeyError, TypeError) as exc:
                logger.error("Skipping malformed category entry %r: %s", entry, exc)
                continue
            new_categories[category.name] = category

        with self._lock:
            changed = new_categories != self._categories
            self._categories = new_categories

        try:
            self._last_mtime = self.taxonomy_file.stat().st_mtime
        except OSError:
            pass

        if changed:
            logger.info("Taxonomy reloaded: %d categories", len(new_categories))
            self._notify()
        return changed

    def _notify(self) -> None:
        for callback in self._on_change_callbacks:
            try:
                callback()
            except Exception:
                logger.exception("Taxonomy change callback raised")

    # -- CRUD (for a future review-queue UI) -----------------------------

    def add_category(self, name: str, path: str, description: str = "", keywords: list[str] | None = None) -> None:
        with self._lock:
            if name in self._categories:
                raise ValueError(f"Category already exists: {name}")
            self._categories[name] = Category(name, path, description, list(keywords or []))
        self._save()
        self._notify()

    def update_category(self, name: str, **changes) -> None:
        with self._lock:
            existing = self._categories.get(name)
            if existing is None:
                raise KeyError(f"No such category: {name}")
            self._categories[name] = replace(existing, **changes)
        self._save()
        self._notify()

    def remove_category(self, name: str) -> None:
        with self._lock:
            if name not in self._categories:
                raise KeyError(f"No such category: {name}")
            del self._categories[name]
        self._save()
        self._notify()

    def _save(self) -> None:
        with self._lock:
            data = {"categories": [asdict(c) for c in self._categories.values()]}
        self.taxonomy_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.taxonomy_file.with_suffix(self.taxonomy_file.suffix + ".tmp")
        tmp_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        tmp_path.replace(self.taxonomy_file)
        try:
            # Record our own write's mtime so the watch thread doesn't treat it as an external edit.
            self._last_mtime = self.taxonomy_file.stat().st_mtime
        except OSError:
            pass

    # -- hot-reload -------------------------------------------------------

    def start_watching(self) -> None:
        if self._watch_thread is not None:
            return
        self._stop_event.clear()
        self._watch_thread = threading.Thread(target=self._watch_loop, daemon=True, name="taxonomy-watch")
        self._watch_thread.start()

    def stop_watching(self) -> None:
        if self._watch_thread is None:
            return
        self._stop_event.set()
        self._watch_thread.join(timeout=5)
        self._watch_thread = None

    def _watch_loop(self) -> None:
        while not self._stop_event.wait(self.reload_interval):
            try:
                if not self.taxonomy_file.exists():
                    continue
                mtime = self.taxonomy_file.stat().st_mtime
                if self._last_mtime is None or mtime != self._last_mtime:
                    self.reload()
            except OSError:
                continue

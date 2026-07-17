"""JSON-backed cache of ExtractionResults keyed by content hash, so an
unchanged file (same bytes, possibly a different path or a metadata-only
touch) is never re-extracted.
"""

from __future__ import annotations

import json
import logging
from collections import OrderedDict
from pathlib import Path

from .models import ExtractionResult

logger = logging.getLogger("file_watcher.extraction_cache")

DEFAULT_MAX_ENTRIES = 500  # each entry holds the full extracted text -- must stay bounded


class ExtractionCache:
    def __init__(self, cache_file: Path, max_entries: int = DEFAULT_MAX_ENTRIES) -> None:
        self.cache_file = Path(cache_file)
        self.max_entries = max_entries
        self._data: OrderedDict[str, dict] = self._load()
        self._evict_overflow()

    def _load(self) -> OrderedDict[str, dict]:
        if not self.cache_file.exists():
            return OrderedDict()
        try:
            raw = json.loads(self.cache_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read extraction cache %s (%s); starting fresh", self.cache_file, exc)
            return OrderedDict()
        return OrderedDict(raw)

    def get(self, content_hash: str | None) -> ExtractionResult | None:
        if not content_hash:
            return None
        raw = self._data.get(content_hash)
        if raw is None:
            return None
        self._data.move_to_end(content_hash)  # LRU touch
        return ExtractionResult.from_dict(raw)

    def set(self, content_hash: str, result: ExtractionResult) -> None:
        self._data[content_hash] = result.to_dict()
        self._data.move_to_end(content_hash)
        self._evict_overflow()
        self._save()

    def _evict_overflow(self) -> None:
        """Every entry holds the full extracted text of a document, so this
        cache would otherwise grow without bound over the life of the app --
        one of the largest sources of unbounded memory growth found in this
        codebase. Evicts least-recently-used entries once over `max_entries`.
        """
        evicted = 0
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)
            evicted += 1
        if evicted:
            logger.info("Extraction cache evicted %d least-recently-used entries (cap: %d)", evicted, self.max_entries)

    def _save(self) -> None:
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.cache_file.with_suffix(self.cache_file.suffix + ".tmp")
        tmp_path.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        tmp_path.replace(self.cache_file)

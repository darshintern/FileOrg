"""The feedback loop: SQLite storage of user corrections, plus the
centroid-drift math that blends confirmed documents into each category's
reference vector. With no LLM to fall back on, this is the main mechanism
that improves accuracy over time.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

from .embedding_matcher import EmbeddingMatcher
from .taxonomy import TaxonomyManager

logger = logging.getLogger("file_watcher.corrections")

# blend_centroid's weighted average decays each older correction's influence
# by (1 - drift_weight) per subsequent correction -- at the default 0.10
# weight, anything past ~200 corrections back contributes a mathematically
# negligible amount (0.9**200 ~= 1e-9) to the final centroid. Capping here
# keeps both the rebuild_centroids() replay cost and the corrections table
# itself bounded, instead of growing (and getting re-read in full on every
# taxonomy edit and app startup) for as long as the app is used.
DEFAULT_MAX_CORRECTIONS_PER_CATEGORY = 200


def blend_centroid(existing: np.ndarray, new_doc_vector: np.ndarray, drift_weight: float) -> np.ndarray:
    """Weighted-average the existing centroid with a newly confirmed
    document's embedding, then re-normalize. `drift_weight` is the weight
    given to the new document (e.g. 0.10 == 90% existing / 10% new).
    """
    blended = (1 - drift_weight) * existing + drift_weight * new_doc_vector
    norm = np.linalg.norm(blended)
    if norm == 0:
        return existing
    return (blended / norm).astype(np.float32)


class CorrectionStore:
    """SQLite-backed record of every confirmed classification."""

    def __init__(self, db_path: str | Path, max_per_category: int = DEFAULT_MAX_CORRECTIONS_PER_CATEGORY) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_per_category = max_per_category
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS corrections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content_hash TEXT,
                    file_path TEXT NOT NULL,
                    text_snippet TEXT,
                    category TEXT NOT NULL,
                    embedding TEXT NOT NULL,
                    timestamp REAL NOT NULL
                )
                """
            )
            self._conn.commit()

    def record(
        self,
        file_path: str,
        category: str,
        text_snippet: str,
        embedding: np.ndarray,
        content_hash: str | None = None,
        timestamp: float | None = None,
    ) -> None:
        ts = timestamp if timestamp is not None else time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO corrections (content_hash, file_path, text_snippet, category, embedding, timestamp) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (content_hash, file_path, text_snippet, category, json.dumps(embedding.tolist()), ts),
            )
            # Keep only the most recent `max_per_category` rows for this
            # category -- see DEFAULT_MAX_CORRECTIONS_PER_CATEGORY for why
            # older ones are safe to drop.
            self._conn.execute(
                """
                DELETE FROM corrections
                WHERE category = ? AND id NOT IN (
                    SELECT id FROM corrections WHERE category = ? ORDER BY timestamp DESC LIMIT ?
                )
                """,
                (category, category, self.max_per_category),
            )
            self._conn.commit()

    def embeddings_for_category_ordered(self, category: str) -> list[np.ndarray]:
        """Embeddings for a category's corrections, oldest first (for replay
        in rebuild_centroids). Capped to the most recent `max_per_category`
        as a defensive backstop -- `record()` already keeps the table itself
        at or under that size, but this also bounds read cost for rows that
        predate this cap (e.g. an existing install upgrading to it).
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT embedding FROM corrections WHERE category = ? ORDER BY timestamp DESC LIMIT ?",
                (category, self.max_per_category),
            ).fetchall()
        # DESC+LIMIT selects the most recent N; reverse back to oldest-first
        # so callers replay them in the same chronological order as before.
        return [np.array(json.loads(row[0]), dtype=np.float32) for row in reversed(rows)]

    def count_for_category(self, category: str) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM corrections WHERE category = ?", (category,)).fetchone()
        return row[0] if row else 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class CorrectionManager:
    """Ties together: the live in-memory centroid cache, the embedding
    model, the taxonomy, and durable correction storage.
    """

    def __init__(self, store: CorrectionStore, matcher: EmbeddingMatcher, taxonomy: TaxonomyManager, drift_weight: float) -> None:
        self.store = store
        self.matcher = matcher
        self.taxonomy = taxonomy
        self.drift_weight = drift_weight
        self._lock = threading.RLock()
        self._centroids: dict[str, np.ndarray] = {}

    def all_centroids(self) -> dict[str, np.ndarray]:
        with self._lock:
            return dict(self._centroids)

    def get_centroid(self, category: str) -> np.ndarray | None:
        with self._lock:
            return self._centroids.get(category)

    def record_correction(
        self,
        file_path: str,
        chosen_category: str,
        extracted_text: str,
        content_hash: str | None = None,
        timestamp: float | None = None,
    ) -> None:
        if self.taxonomy.get(chosen_category) is None:
            raise ValueError(f"Unknown category: {chosen_category}")

        doc_vector = self.matcher.embed_one(extracted_text)
        snippet = extracted_text[:500]
        self.store.record(file_path, chosen_category, snippet, doc_vector, content_hash, timestamp)

        with self._lock:
            current = self._centroids.get(chosen_category)
            self._centroids[chosen_category] = doc_vector if current is None else blend_centroid(current, doc_vector, self.drift_weight)

        logger.info("Recorded correction for %s -> %s", file_path, chosen_category)

    def rebuild_centroids(self) -> None:
        """Recomputes every category's vector from scratch: the base
        description+keywords embedding, replayed through all of that
        category's historical corrections in chronological order.
        """
        categories = self.taxonomy.categories()
        if not categories:
            with self._lock:
                self._centroids = {}
            return

        base_vectors = self.matcher.embed([c.embedding_text() for c in categories])

        new_centroids: dict[str, np.ndarray] = {}
        for category, base_vector in zip(categories, base_vectors):
            centroid = base_vector
            for doc_vector in self.store.embeddings_for_category_ordered(category.name):
                centroid = blend_centroid(centroid, doc_vector, self.drift_weight)
            new_centroids[category.name] = centroid

        with self._lock:
            self._centroids = new_centroids
        logger.info("Rebuilt centroids for %d categories", len(new_centroids))

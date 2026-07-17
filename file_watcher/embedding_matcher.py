"""Local embedding computation and similarity scoring -- no API calls.

Wraps `sentence-transformers`. Model load failure is a hard, loud error:
this step has no LLM fallback, so a broken embedding model must stop
startup rather than silently degrade.
"""

from __future__ import annotations

import logging

import numpy as np

logger = logging.getLogger("file_watcher.embedding_matcher")


class EmbeddingMatcher:
    def __init__(self, model_name: str) -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError(
                "sentence-transformers is required for classification. Install it with `pip install sentence-transformers`."
            ) from exc

        try:
            self._model = SentenceTransformer(model_name)
        except Exception as exc:  # noqa: BLE001 -- deliberately broad: any load failure must be loud, per spec
            raise RuntimeError(f"Failed to load embedding model '{model_name}': {exc}") from exc

        self.model_name = model_name
        logger.info("Loaded embedding model '%s'", model_name)

    def embed(self, texts: list[str]) -> np.ndarray:
        """Batch-embeds a list of strings into L2-normalized vectors, shape (N, dim)."""
        if not texts:
            return np.zeros((0, self._model.get_sentence_embedding_dimension()), dtype=np.float32)
        return np.asarray(
            self._model.encode(texts, convert_to_numpy=True, normalize_embeddings=True, show_progress_bar=False),
            dtype=np.float32,
        )

    def embed_one(self, text: str) -> np.ndarray:
        return self.embed([text])[0]


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Assumes both vectors are already L2-normalized (as EmbeddingMatcher.embed returns)."""
    return float(np.dot(a, b))


def rank_categories(doc_vector: np.ndarray, category_vectors: dict[str, np.ndarray]) -> list[tuple[str, float]]:
    """Returns (category_name, score) pairs sorted by descending similarity."""
    scored = [(name, cosine_similarity(doc_vector, vector)) for name, vector in category_vectors.items()]
    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored

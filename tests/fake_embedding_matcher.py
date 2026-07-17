"""A deterministic test double for EmbeddingMatcher: exact-text -> fixed
vector lookup, so threshold-branching tests can hit every decision path
precisely without loading the real model. Not a test module itself.
"""

from __future__ import annotations

import numpy as np


class FakeEmbeddingMatcher:
    def __init__(self, vector_map: dict[str, np.ndarray]) -> None:
        self.vector_map = vector_map
        self.model_name = "fake"

    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 2), dtype=np.float32)
        return np.array([self._lookup(t) for t in texts], dtype=np.float32)

    def embed_one(self, text: str) -> np.ndarray:
        return self._lookup(text)

    def _lookup(self, text: str) -> np.ndarray:
        if text not in self.vector_map:
            raise KeyError(f"No fake embedding registered for: {text!r}")
        vec = np.asarray(self.vector_map[text], dtype=np.float32)
        norm = np.linalg.norm(vec)
        return (vec / norm).astype(np.float32) if norm else vec


# All test vectors live in 2D with a fixed doc axis of [1, 0], which makes
# it possible to independently dial in an exact cosine similarity for each
# category (see the docstring math in test_classifier.py): place a category
# vector at [s, sign*sqrt(1-s^2)] to get exactly `dot(DOC_AXIS, vector) == s`.
DOC_AXIS = np.array([1.0, 0.0], dtype=np.float32)


def vec_with_similarity(to_doc_axis: float, sign: int = 1) -> np.ndarray:
    other = sign * (max(0.0, 1 - to_doc_axis**2)) ** 0.5
    return np.array([to_doc_axis, other], dtype=np.float32)

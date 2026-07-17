import numpy as np
import pytest

from file_watcher.embedding_matcher import EmbeddingMatcher, cosine_similarity, rank_categories


def test_cosine_similarity_of_identical_vectors_is_one():
    v = np.array([0.6, 0.8], dtype=np.float32)
    assert cosine_similarity(v, v) == pytest.approx(1.0, abs=1e-5)


def test_cosine_similarity_of_orthogonal_vectors_is_zero():
    a = np.array([1.0, 0.0], dtype=np.float32)
    b = np.array([0.0, 1.0], dtype=np.float32)
    assert cosine_similarity(a, b) == pytest.approx(0.0, abs=1e-6)


def test_rank_categories_sorts_descending():
    doc = np.array([1.0, 0.0], dtype=np.float32)
    categories = {
        "low": np.array([0.1, 0.995], dtype=np.float32),
        "high": np.array([0.99, 0.14], dtype=np.float32),
        "mid": np.array([0.5, 0.866], dtype=np.float32),
    }
    ranked = rank_categories(doc, categories)
    assert [name for name, _ in ranked] == ["high", "mid", "low"]
    assert ranked[0][1] > ranked[1][1] > ranked[2][1]


def test_real_model_loads_and_embeds_similar_texts_closer():
    """One real integration check that the actual model is wired correctly
    end-to-end -- everything else uses a deterministic fake for speed.
    """
    matcher = EmbeddingMatcher("all-MiniLM-L6-v2")
    vectors = matcher.embed(
        [
            "Invoice for consulting services rendered in March, amount due $4,500.",
            "Please remit payment for the attached invoice within 30 days.",
            "This Non-Disclosure Agreement is entered into by and between the parties.",
        ]
    )
    sim_invoice_pair = cosine_similarity(vectors[0], vectors[1])
    sim_cross_topic = cosine_similarity(vectors[0], vectors[2])
    assert sim_invoice_pair > sim_cross_topic


def test_missing_dependency_raises_clear_error(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "sentence_transformers":
            raise ImportError("simulated missing dependency")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(RuntimeError, match="sentence-transformers"):
        EmbeddingMatcher("all-MiniLM-L6-v2")

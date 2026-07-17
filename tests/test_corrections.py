import numpy as np
import pytest

from file_watcher.corrections import CorrectionManager, CorrectionStore, blend_centroid
from file_watcher.taxonomy import TaxonomyManager
from tests.fake_embedding_matcher import FakeEmbeddingMatcher, vec_with_similarity, DOC_AXIS


def test_blend_centroid_weighted_average_and_renormalized():
    existing = np.array([1.0, 0.0], dtype=np.float32)
    new_doc = np.array([0.0, 1.0], dtype=np.float32)

    blended = blend_centroid(existing, new_doc, drift_weight=0.1)

    # (0.9, 0.1) normalized
    expected = np.array([0.9, 0.1]) / np.linalg.norm([0.9, 0.1])
    assert blended == pytest.approx(expected, abs=1e-5)
    assert np.linalg.norm(blended) == pytest.approx(1.0, abs=1e-5)


def test_blend_centroid_weight_one_replaces_entirely():
    existing = np.array([1.0, 0.0], dtype=np.float32)
    new_doc = np.array([0.0, 1.0], dtype=np.float32)
    blended = blend_centroid(existing, new_doc, drift_weight=1.0)
    assert blended == pytest.approx(new_doc, abs=1e-5)


def test_correction_store_records_and_reads_back(tmp_path):
    store = CorrectionStore(tmp_path / "corrections.sqlite3")
    vec = np.array([0.5, 0.5], dtype=np.float32)
    store.record("file:///a.pdf", "Invoices", "some invoice text", vec, content_hash="abc123")

    assert store.count_for_category("Invoices") == 1
    embeddings = store.embeddings_for_category_ordered("Invoices")
    assert len(embeddings) == 1
    assert embeddings[0] == pytest.approx(vec)


def test_correction_store_prunes_beyond_max_per_category(tmp_path):
    store = CorrectionStore(tmp_path / "corrections.sqlite3", max_per_category=3)
    for i in range(10):
        store.record(f"file{i}.pdf", "Invoices", f"text {i}", np.array([float(i), 0.0], dtype=np.float32), timestamp=float(i))

    assert store.count_for_category("Invoices") == 3
    embeddings = store.embeddings_for_category_ordered("Invoices")
    assert len(embeddings) == 3
    # Only the most recent 3 (timestamps 7, 8, 9) should survive, oldest-first.
    assert [e[0] for e in embeddings] == pytest.approx([7.0, 8.0, 9.0])


def test_correction_store_pruning_is_per_category(tmp_path):
    store = CorrectionStore(tmp_path / "corrections.sqlite3", max_per_category=2)
    store.record("a.pdf", "Invoices", "a", np.array([1.0, 0.0]), timestamp=1.0)
    store.record("b.pdf", "Invoices", "b", np.array([2.0, 0.0]), timestamp=2.0)
    store.record("c.pdf", "Invoices", "c", np.array([3.0, 0.0]), timestamp=3.0)  # pushes "a" out
    store.record("d.pdf", "Contracts", "d", np.array([4.0, 0.0]), timestamp=1.0)

    assert store.count_for_category("Invoices") == 2
    assert store.count_for_category("Contracts") == 1  # unaffected by Invoices' cap


def test_correction_store_orders_by_timestamp(tmp_path):
    store = CorrectionStore(tmp_path / "corrections.sqlite3")
    store.record("a.pdf", "Invoices", "text a", np.array([1.0, 0.0]), timestamp=100.0)
    store.record("b.pdf", "Invoices", "text b", np.array([0.0, 1.0]), timestamp=50.0)

    ordered = store.embeddings_for_category_ordered("Invoices")
    assert ordered[0] == pytest.approx(np.array([0.0, 1.0]))  # timestamp 50 comes first
    assert ordered[1] == pytest.approx(np.array([1.0, 0.0]))


def _make_taxonomy(tmp_path):
    path = tmp_path / "categories.yaml"
    path.write_text(
        "categories:\n"
        "  - name: Invoices\n"
        "    path: Finance/Invoices\n"
        "    description: invoices-description\n",
        encoding="utf-8",
    )
    return TaxonomyManager(path, reload_interval=999)


def test_record_correction_blends_into_live_centroid(tmp_path):
    taxonomy = _make_taxonomy(tmp_path)
    base_vec = vec_with_similarity(0.6)  # "invoices-description" -> sim 0.6 to DOC_AXIS
    corrected_doc_text = "confirmed invoice document"
    corrected_vec = vec_with_similarity(0.95)

    matcher = FakeEmbeddingMatcher({"invoices-description": base_vec, corrected_doc_text: corrected_vec})
    store = CorrectionStore(tmp_path / "corrections.sqlite3")
    manager = CorrectionManager(store, matcher, taxonomy, drift_weight=0.5)
    manager.rebuild_centroids()

    before = float(np.dot(manager.get_centroid("Invoices"), DOC_AXIS))
    manager.record_correction("some/file.pdf", "Invoices", corrected_doc_text)
    after = float(np.dot(manager.get_centroid("Invoices"), DOC_AXIS))

    assert after > before
    assert store.count_for_category("Invoices") == 1


def test_record_correction_rejects_unknown_category(tmp_path):
    taxonomy = _make_taxonomy(tmp_path)
    matcher = FakeEmbeddingMatcher({"invoices-description": vec_with_similarity(0.6), "some text": vec_with_similarity(0.5)})
    store = CorrectionStore(tmp_path / "corrections.sqlite3")
    manager = CorrectionManager(store, matcher, taxonomy, drift_weight=0.5)
    manager.rebuild_centroids()

    with pytest.raises(ValueError):
        manager.record_correction("f.pdf", "NoSuchCategory", "some text")


def test_rebuild_centroids_replays_all_corrections_in_order(tmp_path):
    taxonomy = _make_taxonomy(tmp_path)
    base_vec = vec_with_similarity(0.6)
    doc1_text, doc1_vec = "doc one", vec_with_similarity(0.9)
    doc2_text, doc2_vec = "doc two", vec_with_similarity(0.95)

    matcher = FakeEmbeddingMatcher({"invoices-description": base_vec, doc1_text: doc1_vec, doc2_text: doc2_vec})
    store = CorrectionStore(tmp_path / "corrections.sqlite3")
    store.record("f1.pdf", "Invoices", doc1_text, doc1_vec, timestamp=1.0)
    store.record("f2.pdf", "Invoices", doc2_text, doc2_vec, timestamp=2.0)

    manager = CorrectionManager(store, matcher, taxonomy, drift_weight=0.5)
    manager.rebuild_centroids()

    # Manually replay the same math to confirm rebuild matches it exactly.
    expected = base_vec / np.linalg.norm(base_vec)
    expected = blend_centroid(expected, doc1_vec, 0.5)
    expected = blend_centroid(expected, doc2_vec, 0.5)

    assert manager.get_centroid("Invoices") == pytest.approx(expected, abs=1e-5)

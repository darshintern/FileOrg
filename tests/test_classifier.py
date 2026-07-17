"""Threshold-branching tests for ClassifierService, using a deterministic
fake embedding matcher (see tests/fake_embedding_matcher.py) so every
decision path is hit precisely instead of depending on real model output.

All test vectors live on a 2D plane with DOC_AXIS = [1, 0] as every
document's embedding. Placing a category vector at
[s, sign*sqrt(1-s^2)] gives an exact, independently-chosen cosine
similarity `s` to every document -- see fake_embedding_matcher.py.
"""

from __future__ import annotations

import numpy as np
import pytest

from file_watcher.classifier import ClassifierService
from file_watcher.config import WatcherConfig
from file_watcher.corrections import CorrectionManager, CorrectionStore
from file_watcher.models import DecisionPath, ExtractionMethod, ExtractionResult, ExtractionStatus
from file_watcher.taxonomy import TaxonomyManager
from tests.fake_embedding_matcher import DOC_AXIS, FakeEmbeddingMatcher, vec_with_similarity

CATEGORIES_YAML = """
categories:
  - name: Invoices
    path: Finance/Invoices
    description: invoices-description
  - name: Contracts
    path: Legal/Contracts
    description: contracts-description
"""


def _make_extraction(text: str, path: str = "/watched/doc.txt") -> ExtractionResult:
    return ExtractionResult(source_path=path, status=ExtractionStatus.SUCCESS, extraction_method=ExtractionMethod.PLAIN_TEXT, text=text)


def _make_service(tmp_path, category_sims: dict, doc_texts: list, config: WatcherConfig | None = None) -> ClassifierService:
    """category_sims: {category_name: desired cosine similarity to every
    document}. Every document's embedding is fixed at DOC_AXIS = [1, 0], and
    each category vector is placed at [s, sign*sqrt(1-s^2)] so that
    dot(DOC_AXIS, category_vector) == s exactly -- see fake_embedding_matcher.py.
    `doc_texts`: the document text strings this test will classify.
    """
    taxonomy_path = tmp_path / "categories.yaml"
    taxonomy_path.write_text(CATEGORIES_YAML, encoding="utf-8")
    taxonomy = TaxonomyManager(taxonomy_path, reload_interval=999)

    vector_map = {"invoices-description": vec_with_similarity(category_sims.get("Invoices", 0.0))}
    vector_map["contracts-description"] = vec_with_similarity(category_sims.get("Contracts", 0.0), sign=-1)
    for text in doc_texts:
        vector_map[text] = DOC_AXIS

    matcher = FakeEmbeddingMatcher(vector_map)
    store = CorrectionStore(tmp_path / "corrections.sqlite3")
    corrections = CorrectionManager(store, matcher, taxonomy, drift_weight=0.5)

    cfg = config or WatcherConfig(taxonomy_file=str(taxonomy_path), corrections_db_file=str(tmp_path / "corrections.sqlite3"))
    return ClassifierService(cfg, taxonomy=taxonomy, matcher=matcher, correction_manager=corrections)


def test_auto_filed_clear_match(tmp_path):
    doc_text = "a clearly worded invoice"
    service = _make_service(tmp_path, {"Invoices": 0.90, "Contracts": 0.10}, [doc_text])
    try:
        result = service.classify(_make_extraction(doc_text))
    finally:
        service.shutdown()

    assert result.decision_path == DecisionPath.AUTO_FILED
    assert result.category == "Invoices"
    assert result.top_score == pytest.approx(0.90, abs=1e-3)


def test_close_call_routes_to_review_regardless_of_score(tmp_path):
    doc_text = "ambiguous document between two categories"
    # Both high (well above auto_file_threshold) but within close_call_margin of each other.
    service = _make_service(tmp_path, {"Invoices": 0.80, "Contracts": 0.78}, [doc_text])
    try:
        result = service.classify(_make_extraction(doc_text))
    finally:
        service.shutdown()

    assert result.decision_path == DecisionPath.REVIEW_CLOSE_CALL
    assert result.category is None


def test_low_confidence_routes_to_review(tmp_path):
    doc_text = "vaguely related document"
    service = _make_service(tmp_path, {"Invoices": 0.60, "Contracts": 0.20}, [doc_text])
    try:
        result = service.classify(_make_extraction(doc_text))
    finally:
        service.shutdown()

    assert result.decision_path == DecisionPath.REVIEW_LOW_CONFIDENCE
    assert result.category is None


def test_uncategorized_below_floor(tmp_path):
    doc_text = "something totally unrelated to any category"
    service = _make_service(tmp_path, {"Invoices": 0.20, "Contracts": 0.10}, [doc_text])
    try:
        result = service.classify(_make_extraction(doc_text))
    finally:
        service.shutdown()

    assert result.decision_path == DecisionPath.REVIEW_UNCATEGORIZED
    assert result.category is None


def test_insufficient_text_short_circuits_before_embedding(tmp_path):
    service = _make_service(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, [])
    try:
        result = service.classify(_make_extraction("hi"))
    finally:
        service.shutdown()

    assert result.decision_path == DecisionPath.REVIEW_INSUFFICIENT_TEXT
    assert result.category is None


def test_no_categories_configured_is_uncategorized_not_a_crash(tmp_path):
    taxonomy_path = tmp_path / "categories.yaml"
    taxonomy_path.write_text("categories: []\n", encoding="utf-8")
    taxonomy = TaxonomyManager(taxonomy_path, reload_interval=999)
    matcher = FakeEmbeddingMatcher({})
    store = CorrectionStore(tmp_path / "corrections.sqlite3")
    corrections = CorrectionManager(store, matcher, taxonomy, drift_weight=0.5)
    cfg = WatcherConfig(taxonomy_file=str(taxonomy_path), corrections_db_file=str(tmp_path / "corrections.sqlite3"))
    service = ClassifierService(cfg, taxonomy=taxonomy, matcher=matcher, correction_manager=corrections)

    try:
        result = service.classify(_make_extraction("some long enough document text to pass the length check"))
    finally:
        service.shutdown()

    assert result.decision_path == DecisionPath.REVIEW_UNCATEGORIZED
    assert result.errors


def test_one_bad_document_does_not_stop_the_batch(tmp_path):
    good_text = "a clearly worded invoice"
    service = _make_service(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, [good_text])
    bad = _make_extraction("this text has no registered fake embedding")
    good = _make_extraction(good_text)

    try:
        results = service.classify_batch([bad, good])
    finally:
        service.shutdown()

    assert results[0].decision_path == DecisionPath.REVIEW_UNCATEGORIZED
    assert results[0].errors
    assert results[1].decision_path == DecisionPath.AUTO_FILED
    assert results[1].category == "Invoices"


def test_centroid_drift_raises_borderline_document_score(tmp_path):
    """Success criterion: after several corrections, a previously borderline
    document scores measurably higher on re-run.
    """
    doc_text = "a borderline invoice-like document"
    taxonomy_path = tmp_path / "categories.yaml"
    taxonomy_path.write_text(CATEGORIES_YAML, encoding="utf-8")
    taxonomy = TaxonomyManager(taxonomy_path, reload_interval=999)

    correction_text = "confirmed real invoice example"
    vector_map = {
        "invoices-description": vec_with_similarity(0.60),
        "contracts-description": vec_with_similarity(0.10, sign=-1),
        doc_text: DOC_AXIS,
        correction_text: vec_with_similarity(0.95),
    }
    matcher = FakeEmbeddingMatcher(vector_map)
    store = CorrectionStore(tmp_path / "corrections.sqlite3")
    corrections = CorrectionManager(store, matcher, taxonomy, drift_weight=0.1)
    cfg = WatcherConfig(taxonomy_file=str(taxonomy_path), corrections_db_file=str(tmp_path / "corrections.sqlite3"), auto_file_threshold=0.75)
    service = ClassifierService(cfg, taxonomy=taxonomy, matcher=matcher, correction_manager=corrections)

    try:
        before = service.classify(_make_extraction(doc_text))
        assert before.decision_path == DecisionPath.REVIEW_LOW_CONFIDENCE

        for i in range(5):
            service.record_correction(f"confirmed_{i}.pdf", "Invoices", correction_text)

        after = service.classify(_make_extraction(doc_text))
    finally:
        service.shutdown()

    assert after.top_score > before.top_score
    assert after.decision_path == DecisionPath.AUTO_FILED
    assert after.category == "Invoices"

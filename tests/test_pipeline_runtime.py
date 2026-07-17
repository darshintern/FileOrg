import time

import pytest

from file_watcher.app_db import AppDatabase, GuiSettings
from file_watcher.classifier import ClassifierService
from file_watcher.config import WatcherConfig
from file_watcher.corrections import CorrectionManager, CorrectionStore
from file_watcher.extractor import ExtractionService
from file_watcher.models import ExtractionMethod, ExtractionResult, ExtractionStatus
from file_watcher.pipeline_runtime import FileNotIndexed, PipelineRuntime, ReviewItemNotFound, UnknownCategory
from file_watcher.taxonomy import TaxonomyManager
from file_watcher.watcher import FolderWatcher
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


def _make_extraction(tmp_path, text: str, filename: str = "doc.txt") -> ExtractionResult:
    path = tmp_path / "inbox" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return ExtractionResult(
        source_path=str(path),
        status=ExtractionStatus.SUCCESS,
        extraction_method=ExtractionMethod.PLAIN_TEXT,
        text=text,
        content_hash=f"hash-of-{filename}-{hash(text)}",
    )


def _make_runtime(tmp_path, category_sims: dict, doc_texts: list) -> PipelineRuntime:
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

    config = WatcherConfig(
        watch_paths=[str(tmp_path / "inbox")],
        state_file=str(tmp_path / "state.json"),
        extraction_cache_file=str(tmp_path / "extraction_cache.json"),
        taxonomy_file=str(taxonomy_path),
        corrections_db_file=str(tmp_path / "corrections.sqlite3"),
    )
    classifier_service = ClassifierService(config, taxonomy=taxonomy, matcher=matcher, correction_manager=corrections)

    gui_settings = GuiSettings(
        onboarding_complete=True,
        organized_root=str(tmp_path / "Organized"),
        pending_staging_folder=str(tmp_path / "PendingReview"),
    )
    app_db = AppDatabase(tmp_path / "app.sqlite3")

    return PipelineRuntime(
        config,
        gui_settings,
        app_db,
        watcher=FolderWatcher(config),
        extraction_service=ExtractionService(config),
        classifier_service=classifier_service,
    )


def test_auto_filed_document_is_moved_and_logged(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")

    runtime._on_extracted(extraction)

    expected_path = tmp_path / "Organized" / "Finance" / "Invoices" / "doc.txt"
    assert expected_path.exists()
    assert not (tmp_path / "inbox" / "doc.txt").exists()

    activity = runtime.db.recent_activity()
    assert len(activity) == 1
    assert activity[0]["category"] == "Invoices"
    assert activity[0]["auto_filed"] == 1

    undo_log = runtime.db.list_undo_log()
    assert len(undo_log) == 1
    assert undo_log[0]["category"] == "Invoices"


def test_review_routes_stage_the_file_and_record_candidates(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.2, "Contracts": 0.1}, ["something unrelated to anything"])
    extraction = _make_extraction(tmp_path, "something unrelated to anything")

    runtime._on_extracted(extraction)

    staged_path = tmp_path / "PendingReview" / "doc.txt"
    assert staged_path.exists()
    assert not (tmp_path / "inbox" / "doc.txt").exists()

    items = runtime.db.list_review_queue()
    assert len(items) == 1
    assert items[0]["reason"] == "review_uncategorized"
    assert items[0]["staged_path"] == str(staged_path)


def test_confirm_review_item_moves_file_and_records_correction(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.2, "Contracts": 0.1}, ["a borderline document"])
    extraction = _make_extraction(tmp_path, "a borderline document")
    runtime._on_extracted(extraction)

    item = runtime.db.list_review_queue()[0]
    moved_path = runtime.confirm_review_item(item["id"], "Invoices")

    assert moved_path == tmp_path / "Organized" / "Finance" / "Invoices" / "doc.txt"
    assert moved_path.exists()
    assert runtime.db.count_review_queue() == 0
    assert runtime.classifier_service.corrections.store.count_for_category("Invoices") == 1


def test_confirm_review_item_with_new_category_creates_it(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.2, "Contracts": 0.1}, ["a warranty card document"])
    extraction = _make_extraction(tmp_path, "a warranty card document")
    runtime._on_extracted(extraction)
    item = runtime.db.list_review_queue()[0]

    moved_path = runtime.confirm_review_item(item["id"], "Warranties", new_category_description="Product warranty documents")

    assert runtime.taxonomy.get("Warranties") is not None
    assert moved_path == tmp_path / "Organized" / "Warranties" / "doc.txt"


def test_confirm_review_item_unknown_category_without_description_raises(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.2, "Contracts": 0.1}, ["some text"])
    extraction = _make_extraction(tmp_path, "some text")
    runtime._on_extracted(extraction)
    item = runtime.db.list_review_queue()[0]

    with pytest.raises(UnknownCategory):
        runtime.confirm_review_item(item["id"], "NoSuchCategory")


def test_confirm_review_item_missing_id_raises(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, [])
    with pytest.raises(ReviewItemNotFound):
        runtime.confirm_review_item(9999, "Invoices")


def test_bulk_confirm_continues_past_one_failure(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.2, "Contracts": 0.1}, ["doc one text", "doc two text"])
    runtime._on_extracted(_make_extraction(tmp_path, "doc one text", "one.txt"))
    runtime._on_extracted(_make_extraction(tmp_path, "doc two text", "two.txt"))
    items = runtime.db.list_review_queue()
    ids = [item["id"] for item in items] + [9999]  # one bogus id mixed in

    result = runtime.bulk_confirm(ids, "Invoices")

    assert len(result["succeeded"]) == 2
    assert len(result["failed"]) == 1
    assert result["failed"][0]["id"] == 9999


def test_undo_restores_file_to_original_location(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")
    runtime._on_extracted(extraction)

    entry = runtime.db.list_undo_log()[0]
    restored = runtime.undo(entry["id"])

    assert restored == tmp_path / "inbox" / "doc.txt"
    assert restored.exists()
    assert runtime.db.get_undo_entry(entry["id"])["undone"] == 1


def test_pause_skips_processing_new_events(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    runtime.pause()
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")

    runtime._on_extracted(extraction)

    assert runtime.db.recent_activity() == []
    assert runtime.db.count_review_queue() == 0
    assert (tmp_path / "inbox" / "doc.txt").exists()  # untouched


def test_auto_filed_document_is_indexed_with_topic(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")

    runtime._on_extracted(extraction)

    entries = runtime.db.list_file_index()
    assert len(entries) == 1
    entry = entries[0]
    assert entry["status"] == "auto_filed"
    assert entry["category"] == "Invoices"
    assert entry["current_path"] == str(tmp_path / "Organized" / "Finance" / "Invoices" / "doc.txt")
    assert entry["topic_heading"] == "a clearly worded invoice"
    assert entry["text_preview"] == "a clearly worded invoice"


def test_review_routed_document_is_indexed_as_pending(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.2, "Contracts": 0.1}, ["something unrelated to anything"])
    extraction = _make_extraction(tmp_path, "something unrelated to anything")

    runtime._on_extracted(extraction)

    entries = runtime.db.list_file_index()
    assert len(entries) == 1
    assert entries[0]["status"] == "pending_review"
    assert entries[0]["category"] is None
    assert entries[0]["current_path"] == str(tmp_path / "PendingReview" / "doc.txt")
    assert entries[0]["topic_heading"] == "something unrelated to anything"


def test_confirm_updates_same_file_index_row_to_confirmed(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.2, "Contracts": 0.1}, ["a borderline document"])
    extraction = _make_extraction(tmp_path, "a borderline document")
    runtime._on_extracted(extraction)
    item = runtime.db.list_review_queue()[0]

    moved_path = runtime.confirm_review_item(item["id"], "Invoices")

    entries = runtime.db.list_file_index()
    assert len(entries) == 1  # same row updated, not a duplicate
    assert entries[0]["status"] == "confirmed"
    assert entries[0]["category"] == "Invoices"
    assert entries[0]["current_path"] == str(moved_path)


def test_undo_marks_file_index_undone_and_preserves_topic(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")
    runtime._on_extracted(extraction)
    original_topic = runtime.db.list_file_index()[0]["topic_heading"]

    entry = runtime.db.list_undo_log()[0]
    restored = runtime.undo(entry["id"])

    entries = runtime.db.list_file_index()
    assert len(entries) == 1
    assert entries[0]["status"] == "undone"
    assert entries[0]["current_path"] == str(restored)
    assert entries[0]["topic_heading"] == original_topic  # content unchanged, topic preserved


def test_reclassify_moves_auto_filed_file_to_new_category(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")
    runtime._on_extracted(extraction)
    entry = runtime.db.list_file_index()[0]
    assert entry["status"] == "auto_filed" and entry["category"] == "Invoices"

    moved_path = runtime.reclassify_file(entry["content_hash"], "Contracts")

    assert moved_path == tmp_path / "Organized" / "Legal" / "Contracts" / "doc.txt"
    assert moved_path.exists()
    assert not (tmp_path / "Organized" / "Finance" / "Invoices" / "doc.txt").exists()

    updated = runtime.db.get_file_index_entry(entry["content_hash"])
    assert updated["status"] == "confirmed"
    assert updated["category"] == "Contracts"
    assert updated["current_path"] == str(moved_path)
    assert updated["topic_heading"] == entry["topic_heading"]  # content unchanged, topic preserved

    # Feeds centroid drift, same as a normal confirmation.
    assert runtime.classifier_service.corrections.store.count_for_category("Contracts") == 1


def test_reclassify_creates_new_category_when_given_a_description(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")
    runtime._on_extracted(extraction)
    entry = runtime.db.list_file_index()[0]

    moved_path = runtime.reclassify_file(entry["content_hash"], "Warranties", new_category_description="Product warranty documents")

    assert runtime.taxonomy.get("Warranties") is not None
    assert moved_path == tmp_path / "Organized" / "Warranties" / "doc.txt"


def test_reclassify_unknown_category_without_description_raises(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")
    runtime._on_extracted(extraction)
    entry = runtime.db.list_file_index()[0]

    with pytest.raises(UnknownCategory):
        runtime.reclassify_file(entry["content_hash"], "NoSuchCategory")


def test_reclassify_missing_content_hash_raises(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, [])
    with pytest.raises(FileNotIndexed):
        runtime.reclassify_file("nonexistent-hash", "Invoices")


def test_reclassify_can_be_undone(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")
    runtime._on_extracted(extraction)
    entry = runtime.db.list_file_index()[0]

    runtime.reclassify_file(entry["content_hash"], "Contracts")
    undo_entry = runtime.db.list_undo_log()[0]
    assert undo_entry["category"] == "Contracts"

    restored = runtime.undo(undo_entry["id"])
    assert restored == tmp_path / "Organized" / "Finance" / "Invoices" / "doc.txt"
    assert restored.exists()


def test_unavailable_folders_detects_missing_watch_path(tmp_path):
    missing = tmp_path / "does_not_exist"
    config = WatcherConfig(watch_paths=[str(missing)], state_file=str(tmp_path / "s.json"))
    gui_settings = GuiSettings(organized_root=str(tmp_path / "Organized"), pending_staging_folder=str(tmp_path / "Pending"))
    app_db = AppDatabase(tmp_path / "app.sqlite3")
    taxonomy_path = tmp_path / "categories.yaml"
    taxonomy_path.write_text("categories: []\n", encoding="utf-8")
    config.taxonomy_file = str(taxonomy_path)
    taxonomy = TaxonomyManager(taxonomy_path, reload_interval=999)
    matcher = FakeEmbeddingMatcher({})
    corrections = CorrectionManager(CorrectionStore(tmp_path / "corr.sqlite3"), matcher, taxonomy, drift_weight=0.5)
    classifier_service = ClassifierService(config, taxonomy=taxonomy, matcher=matcher, correction_manager=corrections)

    runtime = PipelineRuntime(
        config, gui_settings, app_db,
        watcher=FolderWatcher(config), extraction_service=ExtractionService(config), classifier_service=classifier_service,
    )
    assert runtime.unavailable_folders() == [str(missing)]


def test_unavailable_folders_detail_tracks_since_timestamp_stably(tmp_path):
    missing = tmp_path / "does_not_exist"
    config = WatcherConfig(watch_paths=[str(missing)], state_file=str(tmp_path / "s.json"))
    gui_settings = GuiSettings(organized_root=str(tmp_path / "Organized"), pending_staging_folder=str(tmp_path / "Pending"))
    app_db = AppDatabase(tmp_path / "app.sqlite3")
    taxonomy_path = tmp_path / "categories.yaml"
    taxonomy_path.write_text("categories: []\n", encoding="utf-8")
    config.taxonomy_file = str(taxonomy_path)
    taxonomy = TaxonomyManager(taxonomy_path, reload_interval=999)
    matcher = FakeEmbeddingMatcher({})
    corrections = CorrectionManager(CorrectionStore(tmp_path / "corr.sqlite3"), matcher, taxonomy, drift_weight=0.5)
    classifier_service = ClassifierService(config, taxonomy=taxonomy, matcher=matcher, correction_manager=corrections)

    runtime = PipelineRuntime(
        config, gui_settings, app_db,
        watcher=FolderWatcher(config), extraction_service=ExtractionService(config), classifier_service=classifier_service,
    )

    first = runtime.unavailable_folders_detail()
    assert len(first) == 1
    assert first[0]["path"] == str(missing)
    since = first[0]["unavailable_since"]

    # Calling it again later must not reset the "since" timestamp.
    second = runtime.unavailable_folders_detail()
    assert second[0]["unavailable_since"] == since

    # Once the folder is reachable again, it drops out and its tracking resets.
    missing.mkdir()
    assert runtime.unavailable_folders_detail() == []


def test_ignored_file_is_skipped_and_never_requeued(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.2, "Contracts": 0.1}, ["something unrelated to anything"])
    extraction = _make_extraction(tmp_path, "something unrelated to anything")

    runtime._on_extracted(extraction)
    items = runtime.db.list_review_queue()
    assert len(items) == 1

    restored_path = runtime.ignore_review_item(items[0]["id"])
    assert restored_path == tmp_path / "inbox" / "doc.txt"
    assert restored_path.exists()
    assert runtime.db.list_review_queue() == []
    assert runtime.db.is_ignored(extraction.content_hash) is True

    # The watcher sees the exact same file (same content hash) again --
    # it must be skipped entirely, not re-staged for review.
    runtime._on_extracted(extraction)
    assert runtime.db.list_review_queue() == []


def test_ignore_missing_item_raises(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, [])
    with pytest.raises(ReviewItemNotFound):
        runtime.ignore_review_item(9999)


def test_snooze_hides_item_until_next_app_start(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.2, "Contracts": 0.1}, ["something unrelated to anything"])
    extraction = _make_extraction(tmp_path, "something unrelated to anything")
    runtime._on_extracted(extraction)
    item_id = runtime.db.list_review_queue()[0]["id"]

    runtime.snooze_review_item(item_id, time.time() + 3600)
    assert runtime.db.list_review_queue() == []
    assert len(runtime.db.list_snoozed_items()) == 1

    # start() unsnoozes everything unconditionally ("on next app launch").
    runtime.start()
    assert len(runtime.db.list_review_queue()) == 1
    assert runtime.db.list_snoozed_items() == []
    runtime.stop()


def test_snooze_missing_item_raises(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, [])
    with pytest.raises(ReviewItemNotFound):
        runtime.snooze_review_item(9999, time.time() + 3600)


def test_unsnooze_brings_item_back_immediately(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.2, "Contracts": 0.1}, ["something unrelated to anything"])
    extraction = _make_extraction(tmp_path, "something unrelated to anything")
    runtime._on_extracted(extraction)
    item_id = runtime.db.list_review_queue()[0]["id"]

    runtime.snooze_review_item(item_id, time.time() + 3600)
    assert runtime.db.list_review_queue() == []

    runtime.unsnooze_review_item(item_id)
    assert len(runtime.db.list_review_queue()) == 1
    assert runtime.db.list_snoozed_items() == []


def test_unsnooze_missing_item_raises(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, [])
    with pytest.raises(ReviewItemNotFound):
        runtime.unsnooze_review_item(9999)


# -- projects (manual, non-ML grouping) --------------------------------------

def test_move_file_to_project_moves_file_and_preserves_category(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    runtime.gui_settings.projects_root = str(tmp_path / "Projects")
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")
    runtime._on_extracted(extraction)
    entry = runtime.db.list_file_index()[0]
    assert entry["category"] == "Invoices"

    moved_path = runtime.move_file_to_project(entry["content_hash"], "Kitchen Renovation")

    assert moved_path == tmp_path / "Projects" / "Kitchen Renovation" / "doc.txt"
    assert moved_path.exists()

    updated = runtime.db.get_file_index_entry(entry["content_hash"])
    assert updated["project"] == "Kitchen Renovation"
    assert updated["category"] == "Invoices"  # category is untouched by a project move

    activity = runtime.db.recent_activity()
    assert activity[0]["decision_path"] == "moved_to_project"

    undo_log = runtime.db.list_undo_log()
    assert len(undo_log) == 2  # one for the original auto-file, one for this project move
    assert undo_log[0]["dest_path"] == str(moved_path)  # most recent first


def test_move_file_to_project_does_not_record_a_correction(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    runtime.gui_settings.projects_root = str(tmp_path / "Projects")
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")
    runtime._on_extracted(extraction)
    entry = runtime.db.list_file_index()[0]

    store = runtime.classifier_service.corrections.store
    corrections_before = store.count_for_category("Invoices") + store.count_for_category("Contracts")
    runtime.move_file_to_project(entry["content_hash"], "Kitchen Renovation")
    corrections_after = store.count_for_category("Invoices") + store.count_for_category("Contracts")

    assert corrections_after == corrections_before  # a project move must never feed centroid drift


def test_move_file_to_project_missing_content_hash_raises(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, [])
    runtime.gui_settings.projects_root = str(tmp_path / "Projects")
    with pytest.raises(FileNotIndexed):
        runtime.move_file_to_project("nonexistent-hash", "Some Project")


def test_reclassify_clears_project_assignment(tmp_path):
    runtime = _make_runtime(tmp_path, {"Invoices": 0.9, "Contracts": 0.1}, ["a clearly worded invoice"])
    runtime.gui_settings.projects_root = str(tmp_path / "Projects")
    extraction = _make_extraction(tmp_path, "a clearly worded invoice")
    runtime._on_extracted(extraction)
    entry = runtime.db.list_file_index()[0]
    runtime.move_file_to_project(entry["content_hash"], "Kitchen Renovation")

    runtime.reclassify_file(entry["content_hash"], "Contracts")

    updated = runtime.db.get_file_index_entry(entry["content_hash"])
    assert updated["category"] == "Contracts"
    assert updated["project"] is None  # reclassifying moves it out of the project folder

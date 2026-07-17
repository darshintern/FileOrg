import time

from file_watcher.app_db import AppDatabase, GuiSettings, load_gui_settings, save_gui_settings


def test_activity_log_records_and_lists(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    db.add_activity("/a.pdf", "a.pdf", "auto_filed", True, category="Invoices")
    db.add_activity("/b.pdf", "b.pdf", "review_low_confidence", False)

    recent = db.recent_activity()
    assert len(recent) == 2
    assert recent[0]["filename"] == "b.pdf"  # most recent first


def test_count_activity_since(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    now = time.time()
    db.add_activity("/a.pdf", "a.pdf", "auto_filed", True, timestamp=now - 100000)  # old
    db.add_activity("/b.pdf", "b.pdf", "auto_filed", True, timestamp=now)  # recent

    assert db.count_activity_since(now - 10) == 1
    assert db.count_activity_since(now - 200000) == 2


def test_stats_category_breakdown_reflects_file_index_not_activity_log(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    # Same file reprocessed/corrected twice in the activity log, but only
    # one current row in file_index -- category_breakdown must count the
    # latter, not double-count from activity.
    db.add_activity("/a.pdf", "a.pdf", "auto_filed", True, category="Receipts")
    db.add_activity("/a.pdf", "a.pdf", "confirmed", False, category="Personal")
    db.upsert_file_index(content_hash="hash1", current_path="/organized/Personal/a.pdf", filename="a.pdf", status="filed", category="Personal")
    db.upsert_file_index(content_hash="hash2", current_path="/organized/Receipts/b.pdf", filename="b.pdf", status="filed", category="Receipts")

    stats = db.stats()
    assert stats["total_organized"] == 2
    assert {"category": "Personal", "count": 1} in stats["category_breakdown"]
    assert {"category": "Receipts", "count": 1} in stats["category_breakdown"]


def test_stats_daily_trend_groups_by_local_date_within_window(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    now = time.time()
    db.add_activity("/a.pdf", "a.pdf", "auto_filed", True, timestamp=now)
    db.add_activity("/b.pdf", "b.pdf", "auto_filed", True, timestamp=now - 100 * 86400)  # outside the window

    stats = db.stats(trend_days=14)
    assert sum(day["count"] for day in stats["daily_trend"]) == 1
    assert stats["total_activity"] == 2  # unaffected by the trend window
    assert stats["auto_filed_count"] == 2


def test_stats_on_empty_database(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    stats = db.stats()
    assert stats["total_organized"] == 0
    assert stats["category_breakdown"] == []
    assert stats["daily_trend"] == []
    assert stats["total_activity"] == 0
    assert stats["auto_filed_count"] == 0


def test_review_queue_add_list_remove(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    item_id = db.add_review_item(
        staged_path="/staging/doc.pdf",
        original_path="/inbox/doc.pdf",
        filename="doc.pdf",
        extension=".pdf",
        text_snippet="some text",
        candidates=[{"category": "Invoices", "score": 0.6}, {"category": "Contracts", "score": 0.55}],
        reason="review_close_call",
    )
    assert db.count_review_queue() == 1

    item = db.get_review_item(item_id)
    assert item["filename"] == "doc.pdf"
    assert item["candidates"][0]["category"] == "Invoices"

    items = db.list_review_queue()
    assert len(items) == 1

    db.remove_review_item(item_id)
    assert db.count_review_queue() == 0
    assert db.get_review_item(item_id) is None


def test_undo_log_add_list_mark_done(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    entry_id = db.add_undo_entry("/inbox/doc.pdf", "/Finance/Invoices/doc.pdf", "Invoices")

    entries = db.list_undo_log()
    assert len(entries) == 1
    assert entries[0]["undone"] == 0

    db.mark_undo_done(entry_id)
    entry = db.get_undo_entry(entry_id)
    assert entry["undone"] == 1


def test_gui_settings_defaults_and_roundtrip(tmp_path):
    path = tmp_path / "settings.json"
    assert load_gui_settings(path) == GuiSettings()  # missing file -> defaults

    settings = GuiSettings(onboarding_complete=True, organized_root="/Users/x/Organized", notify_auto_filed=True)
    save_gui_settings(settings, path)

    reloaded = load_gui_settings(path)
    assert reloaded == settings


def test_gui_settings_ignores_unknown_keys(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"onboarding_complete": true, "bogus_future_key": 123}', encoding="utf-8")
    settings = load_gui_settings(path)
    assert settings.onboarding_complete is True


def test_file_index_insert_and_list(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    db.upsert_file_index(
        content_hash="hash1",
        current_path="/inbox/doc.pdf",
        filename="doc.pdf",
        status="pending_review",
        extension=".pdf",
        size_bytes=1234,
        topic_heading="Invoice Number 8842",
        topic_keywords=["invoice", "payment"],
        text_preview="Invoice Number 8842. Amount due...",
    )

    entries = db.list_file_index()
    assert len(entries) == 1
    assert entries[0]["filename"] == "doc.pdf"
    assert entries[0]["status"] == "pending_review"
    assert entries[0]["topic_heading"] == "Invoice Number 8842"
    assert entries[0]["topic_keywords"] == ["invoice", "payment"]

    entry = db.get_file_index_entry("hash1")
    assert entry["current_path"] == "/inbox/doc.pdf"


def test_file_index_upsert_updates_same_row_on_move(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    db.upsert_file_index(
        content_hash="hash1", current_path="/inbox/doc.pdf", filename="doc.pdf", status="pending_review",
    )
    db.upsert_file_index(
        content_hash="hash1", current_path="/Organized/Invoices/doc.pdf", filename="doc.pdf",
        status="confirmed", category="Invoices",
    )

    entries = db.list_file_index()
    assert len(entries) == 1  # same row updated, not a second one
    assert entries[0]["current_path"] == "/Organized/Invoices/doc.pdf"
    assert entries[0]["status"] == "confirmed"
    assert entries[0]["category"] == "Invoices"


def test_file_index_preserves_first_seen_at_across_updates(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    db.upsert_file_index(
        content_hash="hash1", current_path="/inbox/doc.pdf", filename="doc.pdf",
        status="pending_review", timestamp=100.0,
    )
    db.upsert_file_index(
        content_hash="hash1", current_path="/Organized/Invoices/doc.pdf", filename="doc.pdf",
        status="confirmed", timestamp=200.0,
    )

    entry = db.get_file_index_entry("hash1")
    assert entry["first_seen_at"] == 100.0
    assert entry["updated_at"] == 200.0


def test_file_index_missing_entry_returns_none(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    assert db.get_file_index_entry("nonexistent") is None


# -- snooze ------------------------------------------------------------------

def _add_item(db, filename="doc.pdf"):
    return db.add_review_item(
        staged_path=f"/staging/{filename}", original_path=f"/inbox/{filename}", filename=filename,
        extension=".pdf", text_snippet="text", candidates=[], reason="review_uncategorized",
    )


def test_count_review_queue_excludes_snoozed_items(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    active_id = _add_item(db, "active.pdf")
    snoozed_id = _add_item(db, "snoozed.pdf")
    db.set_snooze(snoozed_id, time.time() + 3600)

    assert db.count_review_queue() == 1
    assert db.get_review_item(active_id) is not None


def test_snoozed_item_disappears_from_review_queue_and_appears_in_snoozed_list(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    item_id = _add_item(db)

    db.set_snooze(item_id, time.time() + 3600)

    assert db.list_review_queue() == []
    snoozed = db.list_snoozed_items()
    assert len(snoozed) == 1
    assert snoozed[0]["id"] == item_id


def test_expired_snooze_reappears_in_review_queue(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    item_id = _add_item(db)
    db.set_snooze(item_id, time.time() - 1)  # already in the past

    items = db.list_review_queue()  # triggers clear_expired_snoozes as a side effect

    assert len(items) == 1
    assert items[0]["id"] == item_id
    assert db.list_snoozed_items() == []


def test_clear_all_snoozes_ignores_the_timer(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    item_id = _add_item(db)
    db.set_snooze(item_id, time.time() + 999999)  # far in the future

    db.clear_all_snoozes()

    assert len(db.list_review_queue()) == 1
    assert db.list_snoozed_items() == []


# -- ignore list ---------------------------------------------------------

def test_ignored_file_add_check_list_remove(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    assert db.is_ignored("hash1") is False

    db.add_ignored_file("hash1", "doc.pdf", "/inbox/doc.pdf", reason="user_ignored")

    assert db.is_ignored("hash1") is True
    entries = db.list_ignored_files()
    assert len(entries) == 1
    assert entries[0]["filename"] == "doc.pdf"

    db.remove_ignored_file("hash1")
    assert db.is_ignored("hash1") is False
    assert db.list_ignored_files() == []


# -- undo lookup by dest path ----------------------------------------------

def test_get_undo_entry_by_dest_path(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    entry_id = db.add_undo_entry("/inbox/doc.pdf", "/Finance/Invoices/doc.pdf", "Invoices")

    entry = db.get_undo_entry_by_dest_path("/Finance/Invoices/doc.pdf")
    assert entry["id"] == entry_id
    assert db.get_undo_entry_by_dest_path("/no/such/path") is None


# -- schema migration idempotency ------------------------------------------

def test_reopening_database_does_not_error_and_preserves_data(tmp_path):
    db_path = tmp_path / "app.sqlite3"
    db = AppDatabase(db_path)
    item_id = _add_item(db)
    db.close()

    # Simulates an app restart against an already-migrated database file.
    reopened = AppDatabase(db_path)
    assert reopened.get_review_item(item_id) is not None
